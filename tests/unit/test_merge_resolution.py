"""scripts/merge-resolution: what a fixer's merge changed, and whether it turns the door."""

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
Side = merge_resolution.Side
Carry = merge_resolution.Carry
Approval = merge_resolution.Approval

Files = dict[str, str | bytes | None]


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


def write(repo: Path, files: Files) -> None:
    for path, content in files.items():
        target = repo / path
        if content is None:
            target.unlink(missing_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content)


def commit(repo: Path, message: str) -> None:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)


def merged(tmp_path: Path, base: Files, ours: Files, theirs: Files, resolution: Files) -> Path:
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
        files = merge_resolution.check_merge("HEAD")
    return {f.path: f for f in files}


def only(repo: Path) -> Any:
    (f,) = resolve(repo).values()
    return f


def clean(f: Any) -> bool:
    return not (f.outside or f.not_text or f.invented or f.dropped)


def test_reordered_imports_that_keep_both_sides_are_clean(tmp_path: Path) -> None:
    f = only(
        merged(
            tmp_path,
            {"m.py": "import a\nimport b\n\n\ndef f():\n    return 1\n"},
            {"m.py": "import b\nimport a\nimport c\n\n\ndef f():\n    return 1\n"},
            {"m.py": "import a\nimport b\nimport d\n\n\ndef f():\n    return 1\n"},
            {"m.py": "import b\nimport d\nimport a\nimport c\n\n\ndef f():\n    return 1\n"},
        )
    )

    assert clean(f)
    assert (f.conflicted, f.kept) == (True, frozenset({Side.OURS, Side.THEIRS}))


def test_sorting_a_line_git_kept_outside_the_conflict_is_outside_it(tmp_path: Path) -> None:
    f = only(
        merged(
            tmp_path,
            {"m.py": "import a\nimport b\n\n\ndef f():\n    return 1\n"},
            {"m.py": "import b\nimport a\nimport c\n\n\ndef f():\n    return 1\n"},
            {"m.py": "import a\nimport b\nimport d\n\n\ndef f():\n    return 1\n"},
            {"m.py": "import a\nimport b\nimport c\nimport d\n\n\ndef f():\n    return 1\n"},
        )
    )

    assert f.outside


def test_both_sides_of_a_list_kept_are_clean(tmp_path: Path) -> None:
    f = only(
        merged(
            tmp_path,
            {"items.py": 'ITEMS = [\n    "a",\n    "b",\n]\n'},
            {"items.py": 'ITEMS = [\n    "a",\n    "b",\n    "ours",\n]\n'},
            {"items.py": 'ITEMS = [\n    "a",\n    "b",\n    "theirs",\n]\n'},
            {"items.py": 'ITEMS = [\n    "a",\n    "b",\n    "ours",\n    "theirs",\n]\n'},
        )
    )

    assert clean(f)


def test_a_new_reconciling_line_is_invented(tmp_path: Path) -> None:
    f = only(
        merged(
            tmp_path,
            {"m.py": "def f():\n    return 1\n"},
            {"m.py": "def f():\n    return 2\n"},
            {"m.py": "def f():\n    return 3\n"},
            {"m.py": "def f():\n    return max(2, 3)\n"},
        )
    )

    assert f.invented == ["    return max(2, 3)"]
    assert f.dropped == [Side.OURS, Side.THEIRS]


GUARDED = "def f(ok):\n    if ok:\n        delete_all()\n    return 1\n"


def test_moving_a_line_out_of_an_if_is_invented(tmp_path: Path) -> None:
    f = only(
        merged(
            tmp_path,
            {"m.py": GUARDED},
            {"m.py": GUARDED.replace("delete_all()", "delete_all(log=True)")},
            {"m.py": GUARDED.replace("if ok:", "if ok and ready:")},
            {
                "m.py": "def f(ok):\n    if ok and ready:\n        pass\n    delete_all(log=True)\n"
                "    return 1\n"
            },
        )
    )

    assert f.invented == ["        pass", "    delete_all(log=True)"]


def test_keeping_only_this_branchs_side_drops_mains(tmp_path: Path) -> None:
    f = only(
        merged(
            tmp_path,
            {"m.py": "def f():\n    return 1\n"},
            {"m.py": "def f():\n    return 2\n"},
            {"m.py": "def f():\n    return 3\n"},
            {"m.py": "def f():\n    return 2\n"},
        )
    )

    assert (f.whole, f.invented, f.dropped) == (Side.OURS, [], [Side.THEIRS])


def test_bringing_back_what_main_deleted_drops_mains_side(tmp_path: Path) -> None:
    f = only(
        merged(
            tmp_path,
            {"m.py": "def keep():\n    pass\n\n\ndef old(x):\n    return x\n"},
            {"m.py": "def keep():\n    pass\n\n\ndef old(x):\n    return x + 1\n"},
            {"m.py": "def keep():\n    pass\n"},
            {"m.py": "def keep():\n    pass\n\n\ndef old(x):\n    return x + 1\n"},
        )
    )

    assert f.dropped == [Side.THEIRS]


FILLER = "".join(f"# line {i}\n" for i in range(10))


def two(f: str, g: str) -> str:
    return f"def f():\n    return {f}\n{FILLER}def g():\n    return {g}\n"


def test_a_side_dropped_in_one_conflict_counts_though_it_survives_in_another(
    tmp_path: Path,
) -> None:
    f = only(
        merged(
            tmp_path,
            {"m.py": two("0", "0")},
            {"m.py": two("'ours f'", "'ours g'")},
            {"m.py": two("'theirs f'", "'theirs g'")},
            {
                "m.py": two("'theirs f'", "'ours g'").replace(
                    "return 'ours g'", "return 'ours g'\n    return 'theirs g'"
                )
            },
        )
    )

    assert (f.invented, f.dropped) == ([], [Side.OURS])


def test_a_line_moved_from_another_conflict_is_invented_there(tmp_path: Path) -> None:
    f = only(
        merged(
            tmp_path,
            {"m.py": two("0", "0")},
            {"m.py": two("'ours f'", "'ours g'")},
            {"m.py": two("'theirs f'", "'theirs g'")},
            {
                "m.py": two("'theirs f'\n    return 'ours g'", "'theirs g'").replace(
                    "return 'theirs f'", "return 'ours f'\n    return 'theirs f'"
                )
            },
        )
    )

    assert f.invented == ["    return 'ours g'"]


CI = "".join(f"step{i}\n" for i in range(10))
CLEAN_CI: dict[str, Files] = {
    "base": {".github/workflows/ci.yml": CI, "rules.txt": "rules\n"},
    "ours": {".github/workflows/ci.yml": CI.replace("step0", "STEP0"), "rules.txt": "ours\n"},
    "theirs": {".github/workflows/ci.yml": CI.replace("step9", "STEP9"), "rules.txt": "theirs\n"},
}


def test_a_file_git_merged_cleanly_is_not_written_by_the_resolution(tmp_path: Path) -> None:
    repo = merged(tmp_path, **CLEAN_CI, resolution={"rules.txt": "ours\ntheirs\n"})

    files = resolve(repo)
    assert list(files) == ["rules.txt"]
    assert clean(files["rules.txt"])


def test_reverting_a_change_git_merged_cleanly_is_outside_the_conflicts(tmp_path: Path) -> None:
    repo = merged(
        tmp_path,
        **CLEAN_CI,
        resolution={
            "rules.txt": "ours\ntheirs\n",
            ".github/workflows/ci.yml": CI.replace("step0", "STEP0"),
        },
    )

    files = resolve(repo)
    assert files[".github/workflows/ci.yml"].outside
    assert files[".github/workflows/ci.yml"].whole == Side.OURS


def test_deleting_a_file_main_added_is_outside_the_conflicts(tmp_path: Path) -> None:
    repo = merged(
        tmp_path,
        {"rules.txt": "rules\n"},
        {"rules.txt": "ours\n"},
        {"rules.txt": "theirs\n", "new.py": "x = 1\n"},
        {"rules.txt": "ours\ntheirs\n", "new.py": None},
    )

    new = resolve(repo)["new.py"]
    assert (new.deleted, new.outside) == (True, True)


def test_changing_a_line_next_to_a_conflict_is_outside_it(tmp_path: Path) -> None:
    f = only(
        merged(
            tmp_path,
            {"m.py": f"x = 1\n{FILLER}"},
            {"m.py": f"x = 2\n{FILLER}"},
            {"m.py": f"x = 3\n{FILLER}"},
            {"m.py": "x = 2\nx = 3\n" + FILLER.replace("# line 9", "# line nine")},
        )
    )

    assert f.outside


def test_a_modify_delete_conflict_is_not_text(tmp_path: Path) -> None:
    f = only(
        merged(
            tmp_path,
            {"m.py": "x = 1\n"},
            {"m.py": "x = 2\n"},
            {"m.py": None},
            {"m.py": "x = 2\n"},
        )
    )

    assert (f.conflicted, f.not_text) == (True, True)


def test_a_binary_conflict_is_not_text(tmp_path: Path) -> None:
    f = only(
        merged(
            tmp_path,
            {"logo.bin": b"\x00base\x00"},
            {"logo.bin": b"\x00ours\x00"},
            {"logo.bin": b"\x00theirs\x00"},
            {"logo.bin": b"\x00both\x00"},
        )
    )

    assert (f.conflicted, f.not_text) == (True, True)


def run_main(
    repo: Path, judged: str | None = "door=two-way\n", approved: bool = False
) -> list[str]:
    scratch = repo / ".git"
    (scratch / "labels").write_text("")
    args = ["--merge", "HEAD", "--base-name", "main", "--labels-file", str(scratch / "labels")]
    args += ["--account", str(scratch / "account.md"), "--pr", "319"]
    args += ["--approved"] if approved else []
    if judged is not None:
        (scratch / "judged").write_text(judged)
        args += ["--judged", str(scratch / "judged"), "--judged-tip", str(scratch / "judged")]
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=repo,
        env=own_repo_env(),
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()


SIMPLE: dict[str, Files] = {
    "base": {"m.py": "x = 1\n"},
    "ours": {"m.py": "x = 2\n"},
    "theirs": {"m.py": "x = 3\n"},
}


def test_the_command_prints_fixed_tokens_and_writes_the_account(tmp_path: Path) -> None:
    repo = merged(tmp_path, **SIMPLE, resolution={"m.py": "x = 2\nx = 3\n"})

    assert run_main(repo) == [
        "paths=ok",
        "secret=no",
        "protected=no",
        "one_way=no",
        "approval=none",
    ]
    assert run_main(repo, judged=None)[-2] == "one_way=yes"
    assert (
        (repo / ".git" / "account.md")
        .read_text()
        .startswith("- `m.py` (conflict): kept changes from both sides.\n")
    )


def test_a_file_name_with_a_newline_stops_before_any_other_output(tmp_path: Path) -> None:
    repo = merged(
        tmp_path,
        **SIMPLE,
        resolution={"m.py": "x = 2\nx = 3\n", "evil\nresult=0000": "x\n"},
    )

    assert run_main(repo) == ["paths=unsafe"]


def test_writing_under_github_during_the_resolution_is_protected(tmp_path: Path) -> None:
    repo = merged(
        tmp_path,
        {"rules.txt": "rules\n", ".github/x.yml": "a: 1\n"},
        {"rules.txt": "ours\n"},
        {"rules.txt": "theirs\n"},
        {"rules.txt": "ours\ntheirs\n", ".github/x.yml": "a: 1\nb: 2\n"},
    )

    assert "protected=yes" in run_main(repo)


def test_a_secret_in_the_resolution_is_caught(tmp_path: Path) -> None:
    token = "ghp_" + "x" * 30
    repo = merged(tmp_path, **SIMPLE, resolution={"m.py": f"x = 2\nx = 3\nt = '{token}'\n"})

    assert "secret=yes" in run_main(repo)


def resolution(**kwargs: Any) -> Any:
    fields: dict[str, Any] = {"path": "m.py", "conflicted": True}
    fields["kept"] = frozenset({Side.OURS, Side.THEIRS})
    return merge_resolution.FileResolution(**{**fields, **kwargs})


def test_a_clean_resolution_on_a_two_way_pr_stays_two_way() -> None:
    verdict = merge_resolution.door("door=two-way\n", set(), [resolution()])
    text = merge_resolution.account([resolution()], verdict, "main")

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
            "Became one-way during conflict resolution: the merge wrote lines neither side "
            "wrote there, in `m.py`",
        ),
        (
            "door=two-way\n",
            set(),
            [resolution(conflicted=False, outside=True)],
            "the merge changed what git had merged on its own, in `m.py`",
        ),
        ("door=two-way\n", set(), [resolution(not_text=True)], "can't show as text"),
        (
            "door=two-way\n",
            {"door:one-way"},
            [resolution(dropped=[Side.THEIRS])],
            "It was already (`door:one-way`), and the merge dropped one side of a conflict "
            "entirely, in `m.py`.",
        ),
    ],
)
def test_the_door_turns_one_way_and_says_why(
    judged: str | None, labels: set[str], files: list[Any], reason: str
) -> None:
    verdict = merge_resolution.door(judged, labels, files)
    text = merge_resolution.account(files, verdict, "main")

    assert verdict.one_way
    assert reason in text
    assert "Auto-merge is off: Brandon merges this himself." in text


def test_the_account_names_sides_and_quotes_lines_without_backticks_or_secrets() -> None:
    lines = ["a = `b`", "token = 'ghp_" + "x" * 30 + "'", "c", "d"]
    line = merge_resolution.file_line(
        resolution(invented=lines, dropped=[Side.THEIRS, Side.THEIRS, Side.OURS]), "main"
    )

    assert line == (
        "- `m.py` (conflict): kept changes from both sides, and wrote 4 lines neither side wrote "
        "there: `a = 'b'`, `token = '[redacted]'`, `c` and 1 more, and dropped this branch's "
        "side of a conflict entirely, and dropped `main`'s side of 2 conflicts entirely."
    )


TIP = "5 merge rules: scripts/merge-risk (scripts/merge-risk)\ndoor=one-way\n"
SPOOL = "2 spool deletion: computer_history/sources/capture_spool/spool.py (spool.py)\n"


@pytest.mark.parametrize(
    ("approved", "files", "judged", "expected"),
    [
        (False, [resolution()], TIP, Carry.NONE),
        (False, [resolution(invented=["x = 4"])], TIP, Carry.NONE),
        (True, [resolution(), resolution(path="n.py", whole=Side.OURS)], TIP, Carry.CARRIES),
        (
            True,
            [resolution()],
            "5 merge rules: scripts/merge-risk (removes or changes a line: x)\ndoor=one-way\n",
            Carry.CARRIES,
        ),
        (True, [resolution(), resolution(path="n.py", invented=["x = 4"])], TIP, Carry.REVOKED),
        (True, [resolution(dropped=[Side.THEIRS])], TIP, Carry.REVOKED),
        (True, [resolution(conflicted=False, outside=True)], TIP, Carry.REVOKED),
        (True, [resolution(not_text=True)], TIP, Carry.REVOKED),
        (True, [resolution()], SPOOL + TIP, Carry.REVOKED),
        (True, [resolution()], None, Carry.REVOKED),
    ],
    ids=[
        "unapproved",
        "unapproved-rewrite",
        "kept-both",
        "same-reason-other-detail",
        "invented",
        "dropped",
        "outside",
        "not-text",
        "new-one-way-reason",
        "couldnt-judge",
    ],
)
def test_an_approval_carries_over_only_a_merge_that_kept_both_sides_and_no_new_reason(
    approved: bool, files: list[Any], judged: str | None, expected: Any
) -> None:
    assert merge_resolution.carried(approved, files, TIP, judged).carry is expected


def test_a_revoked_approval_says_each_reason() -> None:
    files = [resolution(invented=["x = 4"])]
    approval = merge_resolution.carried(True, files, TIP, SPOOL + TIP)

    assert approval.reasons == [
        "the merge did more than keep both sides, in `m.py`",
        "the merged diff is one-way for reasons the approved tip wasn't: "
        "2 spool deletion: computer_history/sources/capture_spool/spool.py",
    ]


def test_the_account_says_whether_the_approval_carried_over() -> None:
    files = [resolution(invented=["x = 4"])]
    verdict = merge_resolution.door("door=two-way\n", {"door:one-way"}, files)
    kept = merge_resolution.carried(True, [resolution()], TIP, TIP)
    rewritten = merge_resolution.carried(True, files, TIP, TIP)

    carries = merge_resolution.account([resolution()], verdict, "main", kept, "319")
    revoked = merge_resolution.account(files, verdict, "main", rewritten, "319")

    assert "Brandon's approval carries over" in carries
    assert "Auto-merge is off" not in carries
    assert (
        "Brandon's approval doesn't carry over: the merge did more than keep both sides, in "
        "`m.py`." in revoked
    )
    assert "`gh pr edit 319 --add-label approved`" in revoked
    assert "Auto-merge is off: Brandon merges this himself." in revoked


def test_the_command_carries_an_approval_over_a_merge_that_kept_both_sides(tmp_path: Path) -> None:
    repo = merged(tmp_path / "kept", **SIMPLE, resolution={"m.py": "x = 2\nx = 3\n"})
    rewritten = merged(tmp_path / "rewritten", **SIMPLE, resolution={"m.py": "x = 5\n"})

    assert run_main(repo, approved=True)[-1] == "approval=carries"
    assert run_main(repo, judged=None, approved=True)[-1] == "approval=revoked"
    assert run_main(rewritten, approved=True)[-1] == "approval=revoked"
    assert run_main(rewritten)[-1] == "approval=none"
