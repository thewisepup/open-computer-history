"""scripts/merge-resolution: what a conflict fixer's merge wrote, and whether it turns the door."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "merge-resolution"


def load_script() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("merge_resolution", str(SCRIPT))
    spec = importlib.util.spec_from_loader("merge_resolution", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["merge_resolution"] = module
    loader.exec_module(module)
    return module


merge_resolution = load_script()


def own_repo_env() -> dict[str, str]:
    """The environment minus the GIT_ variables a git hook sets, so git stays in the temp repo."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return {**env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(cwd: Path, *args: str, check: bool = True) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        env=own_repo_env(),
        check=check,
        capture_output=True,
        text=True,
    ).stdout


@contextmanager
def inside(repo: Path) -> Iterator[None]:
    """Run the script's git calls in the temp repo with the hook's GIT_ variables gone."""
    saved_cwd, saved_env = Path.cwd(), dict(os.environ)
    os.chdir(repo)
    os.environ.clear()
    os.environ.update(own_repo_env())
    try:
        yield
    finally:
        os.chdir(saved_cwd)
        os.environ.clear()
        os.environ.update(saved_env)


def write(repo: Path, files: dict[str, str]) -> None:
    for path, text in files.items():
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text(text)


def commit(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


def merged(
    tmp_path: Path,
    base: dict[str, str],
    ours: dict[str, str],
    theirs: dict[str, str],
    resolution: dict[str, str],
) -> Path:
    """A repo whose HEAD merges main into pr, with the resolution written over git's result."""
    tmp_path.mkdir(exist_ok=True)
    git(tmp_path, "init", "-q", "-b", "main")
    assert (
        Path(git(tmp_path, "rev-parse", "--absolute-git-dir").strip())
        == (tmp_path / ".git").resolve()
    )
    write(tmp_path, base)
    commit(tmp_path, "base")
    git(tmp_path, "checkout", "-q", "-b", "pr")
    write(tmp_path, ours)
    commit(tmp_path, "ours")
    git(tmp_path, "checkout", "-q", "main")
    write(tmp_path, theirs)
    commit(tmp_path, "theirs")
    git(tmp_path, "checkout", "-q", "pr")
    git(tmp_path, "merge", "-q", "--no-ff", "--no-commit", "main", check=False)
    write(tmp_path, resolution)
    commit(tmp_path, "merge main")
    return tmp_path


def resolve(repo: Path) -> dict[str, Any]:
    with inside(repo):
        files = merge_resolution.resolve("HEAD", "main")
    return {f.path: f for f in files}


IMPORTS = "import a\nimport b\n\n\ndef f():\n    return 1\n"


def test_reordered_imports_that_keep_both_sides_invent_nothing(tmp_path: Path) -> None:
    repo = merged(
        tmp_path,
        {"m.py": IMPORTS},
        {"m.py": "import b\nimport a\nimport c\n\n\ndef f():\n    return 1\n"},
        {"m.py": "import a\nimport b\nimport d\n\n\ndef f():\n    return 1\n"},
        {"m.py": "import a\nimport b\nimport c\nimport d\n\n\ndef f():\n    return 1\n"},
    )

    (f,) = resolve(repo).values()
    assert (f.path, f.conflicted, f.invented, f.dropped) == ("m.py", True, [], [])
    assert f.how == "kept changes from both sides"


LIST = 'ITEMS = [\n    "a",\n    "b",\n]\n'


def test_both_sides_of_a_list_kept_invent_nothing(tmp_path: Path) -> None:
    repo = merged(
        tmp_path,
        {"items.py": LIST},
        {"items.py": 'ITEMS = [\n    "a",\n    "b",\n    "ours",\n]\n'},
        {"items.py": 'ITEMS = [\n    "a",\n    "b",\n    "theirs",\n]\n'},
        {"items.py": 'ITEMS = [\n    "a",\n    "b",\n    "ours",\n    "theirs",\n]\n'},
    )

    (f,) = resolve(repo).values()
    assert (f.invented, f.dropped) == ([], [])


def test_a_new_reconciling_line_is_invented(tmp_path: Path) -> None:
    repo = merged(
        tmp_path,
        {"m.py": "def f():\n    return 1\n"},
        {"m.py": "def f():\n    return 2\n"},
        {"m.py": "def f():\n    return 3\n"},
        {"m.py": "def f():\n    return max(2, 3)\n"},
    )

    (f,) = resolve(repo).values()
    assert f.invented == ["    return max(2, 3)"]
    assert f.dropped == ["this branch", "`main`"]


def test_reindenting_a_line_does_not_invent_it(tmp_path: Path) -> None:
    repo = merged(
        tmp_path,
        {"m.py": "x = 1\n"},
        {"m.py": "x = 2\n"},
        {"m.py": "if True:\n    x = 3\n"},
        {"m.py": "if True:\n  x   = 3\nx = 2\n"},
    )

    (f,) = resolve(repo).values()
    assert f.invented == []


def test_keeping_only_this_branchs_side_drops_mains(tmp_path: Path) -> None:
    repo = merged(
        tmp_path,
        {"m.py": "def f():\n    return 1\n"},
        {"m.py": "def f():\n    return 2\n"},
        {"m.py": "def f():\n    return 3\n"},
        {"m.py": "def f():\n    return 2\n"},
    )

    (f,) = resolve(repo).values()
    assert (f.invented, f.dropped) == ([], ["`main`"])
    assert f.how == "kept this branch's version whole"


def test_bringing_back_what_main_deleted_drops_mains_side(tmp_path: Path) -> None:
    repo = merged(
        tmp_path,
        {"m.py": "def keep():\n    pass\n\n\ndef old(x):\n    return x\n"},
        {"m.py": "def keep():\n    pass\n\n\ndef old(x):\n    return x + 1\n"},
        {"m.py": "def keep():\n    pass\n"},
        {"m.py": "def keep():\n    pass\n\n\ndef old(x):\n    return x + 1\n"},
    )

    (f,) = resolve(repo).values()
    assert f.dropped == ["`main`"]


def test_a_file_git_merged_cleanly_is_not_written_by_the_resolution(tmp_path: Path) -> None:
    ci = "".join(f"step{i}\n" for i in range(10))
    repo = merged(
        tmp_path,
        {".github/workflows/ci.yml": ci, "rules.txt": "rules\n"},
        {".github/workflows/ci.yml": ci.replace("step0", "STEP0"), "rules.txt": "ours\n"},
        {".github/workflows/ci.yml": ci.replace("step9", "STEP9"), "rules.txt": "theirs\n"},
        {"rules.txt": "ours\ntheirs\n"},
    )

    assert list(resolve(repo)) == ["rules.txt"]


def test_writing_under_github_during_the_resolution_is_protected(tmp_path: Path) -> None:
    repo = merged(
        tmp_path,
        {"rules.txt": "rules\n", ".github/x.yml": "a: 1\n"},
        {"rules.txt": "ours\n"},
        {"rules.txt": "theirs\n"},
        {"rules.txt": "ours\ntheirs\n", ".github/x.yml": "a: 1\nb: 2\n"},
    )

    out = run_main(repo, judged="door=two-way\n")
    assert out[0] == "protected=.github/x.yml"


def test_an_edit_outside_the_conflicts_counts_too(tmp_path: Path) -> None:
    repo = merged(
        tmp_path,
        {"m.py": "x = 1\n", "caller.py": "f(1)\n"},
        {"m.py": "x = 2\n"},
        {"m.py": "x = 3\n"},
        {"m.py": "x = 2\nx = 3\n", "caller.py": "f(1, 2)\n"},
    )

    files = resolve(repo)
    assert (files["caller.py"].conflicted, files["caller.py"].invented) == (False, ["f(1, 2)"])


def resolution(**kwargs: object) -> Any:
    fields: dict[str, object] = {
        "path": "m.py",
        "conflicted": True,
        "how": "kept changes from both sides",
        "invented": [],
        "dropped": [],
    }
    return merge_resolution.FileResolution(**{**fields, **kwargs})


def test_a_clean_resolution_on_a_two_way_pr_stays_two_way() -> None:
    verdict = merge_resolution.door(
        "no changed file matches\ndoor=two-way\n", set(), [resolution()]
    )
    text = merge_resolution.account([resolution()], verdict)

    assert not verdict.one_way
    assert "Door: two-way" in text
    assert "review" not in text.lower()


@pytest.mark.parametrize(
    ("judged", "labels", "files", "reason"),
    [
        ("door=two-way\n", {"door:one-way"}, [], "It was already (`door:one-way`)."),
        (None, set(), [], "couldn't judge the merged diff"),
        (
            "4 update and install: computer_history/stable/a.py (computer_history/stable/**)\n"
            "door=one-way\n",
            set(),
            [],
            "Became one-way during conflict resolution: the merged diff touches one-way paths: "
            "4 update and install: computer_history/stable/a.py",
        ),
        (
            "door=two-way\n",
            set(),
            [resolution(invented=["return max(2, 3)"])],
            "Became one-way during conflict resolution: the merge wrote lines neither side had, "
            "in `m.py`",
        ),
        (
            "door=two-way\n",
            {"door:one-way"},
            [resolution(dropped=["`main`"])],
            "It was already (`door:one-way`), and the merge dropped one side of a conflict "
            "entirely, in `m.py`.",
        ),
    ],
)
def test_the_door_turns_one_way_and_says_why(
    judged: str | None, labels: set[str], files: list[Any], reason: str
) -> None:
    verdict = merge_resolution.door(judged, labels, files)
    text = merge_resolution.account(files, verdict)

    assert verdict.one_way
    assert reason in text
    assert "waits for Brandon's `one-way-ok`" in text


def test_the_account_quotes_invented_lines_without_backticks_or_secrets() -> None:
    lines = ["a = `b`", "token = 'ghp_" + "x" * 30 + "'", "c", "d"]
    line = merge_resolution.file_line(resolution(invented=lines, dropped=["`main`", "`main`"]))

    assert line == (
        "- `m.py` (conflict): kept changes from both sides, and wrote 4 lines neither side had: "
        "`a = 'b'`, `token = '[redacted]'`, `c` and 1 more, and dropped `main`'s side of "
        "2 conflicts entirely."
    )


def run_main(repo: Path, judged: str | None) -> list[str]:
    scratch = repo / ".git"
    (scratch / "labels").write_text("")
    args = ["--merge", "HEAD", "--base-name", "main", "--labels-file", str(scratch / "labels")]
    args += ["--account", str(scratch / "account.md")]
    if judged is not None:
        (scratch / "judged").write_text(judged)
        args += ["--judged", str(scratch / "judged")]
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=repo,
        env=own_repo_env(),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()


def test_the_command_prints_outputs_and_writes_the_account(tmp_path: Path) -> None:
    repo = merged(
        tmp_path / "r",
        {"m.py": "x = 1\n"},
        {"m.py": "x = 2\n"},
        {"m.py": "x = 3\n"},
        {"m.py": "x = 2\nx = 3\n"},
    )

    assert run_main(repo, judged="door=two-way\n") == ["protected=", "one_way=false"]
    assert run_main(repo, judged=None) == ["protected=", "one_way=true"]
    assert (
        (repo / ".git" / "account.md")
        .read_text()
        .startswith("- `m.py` (conflict): kept changes from both sides.\n")
    )
