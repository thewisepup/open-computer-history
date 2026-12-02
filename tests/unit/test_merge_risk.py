"""scripts/merge-risk: which pull requests are one-way doors, and what holds them."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "merge-risk"


def load_script() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("merge_risk", str(SCRIPT))
    spec = importlib.util.spec_from_loader("merge_risk", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["merge_risk"] = module
    loader.exec_module(module)
    return module


merge_risk = load_script()
RULES = merge_risk.parse_rules((REPO / merge_risk.RULES).read_text(encoding="utf-8"))


def triggers(*paths: str, deleted: tuple[str, ...] = ()) -> set[int]:
    changes = [merge_risk.Change(p, False) for p in paths]
    changes += [merge_risk.Change(p, True) for p in deleted]
    return {int(rule.trigger[0]) for _, rule in merge_risk.one_way_matches(changes, RULES)}


@pytest.mark.parametrize(
    ("glob", "path", "matched"),
    [
        ("computer_history/stable/**", "computer_history/stable/updates/swapping.py", True),
        ("computer_history/stable/**", "computer_history/stable.py", False),
        ("docs/agents/merge-risk*", "docs/agents/merge-risk-paths.txt", True),
        ("docs/agents/merge-risk*", "docs/agents/merge-risk/notes.md", False),
        (".env*", ".env.production.local", True),
        ("scripts/ci-changes", "scripts/ci-changes.bak", False),
        ("tests/conftest.py", "tests/unit/conftest.py", False),
        ("a/?.py", "a/b.py", True),
        ("a/?.py", "a/bc.py", False),
    ],
)
def test_star_stays_in_one_folder_and_double_star_crosses_them(
    glob: str, path: str, matched: bool
) -> None:
    assert bool(merge_risk.compile_glob(glob).match(path)) is matched


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (
            (
                "computer_history/sources/activitywatch/pull.py",
                "tests/unit/test_aw_adapter.py",
                "docs/DESIGN.md",
            ),
            {1},
        ),
        (
            (
                "capture-agent/Sources/CaptureAgent/SpoolWriter.swift",
                "computer_history/sources/capture_spool/spool.py",
            ),
            {2, 3},
        ),
        (("capture-agent/scripts/install.sh", "computer_history/host/live.py"), {3}),
        (
            ("computer_history/stable/updates/rolling_back.py", "computer_history/cli/update.py"),
            {4},
        ),
        ((".claude/hooks/guard-live-data.py", "tests/unit/test_guard_live_data.py"), {5}),
        ((".github/workflows/fix-conflicts.yml",), {5}),
        (("docs/agents/merge-risk-paths.txt",), {5}),
        (
            (
                "computer_history/status/report.py",
                "computer_history/cli/status.py",
                "tests/unit/test_status_report.py",
                "capture-agent/Tests/CaptureAgentTests/SpoolWriterTests.swift",
            ),
            set(),
        ),
    ],
    ids=[
        "241-afk",
        "240-spool",
        "242-relaunch",
        "199-rollback",
        "226-hook",
        "183-ci",
        "rules",
        "two-way",
    ],
)
def test_past_pull_requests_get_the_door_the_rubric_gives_them(
    paths: tuple[str, ...], expected: set[int]
) -> None:
    assert triggers(*paths) == expected


def test_deleting_a_test_is_one_way_and_editing_one_is_not() -> None:
    assert triggers("tests/unit/test_install.py") == set()
    assert triggers(deleted=("tests/unit/test_install.py",)) == {5}


def test_every_rule_is_tagged_with_its_trigger() -> None:
    assert RULES
    with pytest.raises(ValueError, match="line 2"):
        merge_risk.parse_rules("# a comment\ncomputer_history/x.py\n")


def test_a_rename_counts_its_old_path_as_changed() -> None:
    output = "R090\0computer_history/stable/gate.py\0computer_history/gate.py\0D\0tests/x.py\0"
    assert merge_risk.parse_name_status(output) == [
        merge_risk.Change("computer_history/stable/gate.py", False),
        merge_risk.Change("computer_history/gate.py", False),
        merge_risk.Change("tests/x.py", True),
    ]


def own_repo_env() -> dict[str, str]:
    """The environment minus the GIT_ variables a git hook sets, so git stays in the temp repo."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    return {**env, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        env=own_repo_env(),
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def judge(cwd: Path) -> list[str]:
    out = subprocess.run(
        [sys.executable, str(SCRIPT), "judge", "--base", "main", "--head", "pr"],
        cwd=cwd,
        env=own_repo_env(),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return out.splitlines()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q", "-b", "main")
    assert (
        Path(git(tmp_path, "rev-parse", "--absolute-git-dir").strip())
        == (tmp_path / ".git").resolve()
    )
    (tmp_path / "guard").mkdir()
    (tmp_path / "guard" / "hook.py").write_text("x = 1\n")
    (tmp_path / "notes.md").write_text("notes\n")
    return tmp_path


def commit(cwd: Path, message: str) -> None:
    git(cwd, "add", "-A")
    git(cwd, "commit", "-q", "-m", message)


def write_rules(cwd: Path, text: str) -> None:
    (cwd / merge_risk.RULES).parent.mkdir(parents=True, exist_ok=True)
    (cwd / merge_risk.RULES).write_text(text)


def test_the_rules_come_from_the_base_so_a_pull_request_cant_loosen_them(repo: Path) -> None:
    write_rules(repo, "guard/**  # 5 guardrail\n")
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "pr")
    write_rules(repo, "# nothing is one-way any more\n")
    (repo / "guard" / "hook.py").write_text("x = 2\n")
    commit(repo, "loosen")

    assert judge(repo) == ["5 guardrail: guard/hook.py (guard/**)", "door=one-way"]


def test_a_rule_added_on_the_head_does_not_apply_yet(repo: Path) -> None:
    write_rules(repo, "guard/**  # 5 guardrail\n")
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "pr")
    write_rules(repo, "guard/**  # 5 guardrail\nnotes.md  # 7 product\n")
    (repo / "notes.md").write_text("changed\n")
    commit(repo, "tighten")

    assert judge(repo)[-1] == "door=two-way"


def test_a_base_without_rules_makes_every_pull_request_one_way(repo: Path) -> None:
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "pr")
    (repo / "notes.md").write_text("changed\n")
    commit(repo, "docs")

    assert judge(repo) == [
        f"main has no {merge_risk.RULES}, so every pull request is one-way",
        "door=one-way",
    ]


FILLED_RISK = """## Risk
- Why you're reading this: touches the spool handoff.
- What could go wrong: a record is lost.

## Testing
"""


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        (FILLED_RISK, None),
        (FILLED_RISK.replace("\n", "\r\n"), None),
        ("## What this does\n- x\n", "no '## Risk' section"),
        ("## Risk\n\nNone: two-way door\n\n## Testing\n", "says None"),
        ("## Risk\n- none\n", "says None"),
        ("## Risk\n<!-- fill in -->\n- Why you're reading this:\n-\n## Testing\n", "is empty"),
    ],
    ids=["filled", "crlf", "missing", "none-two-way", "none-bullet", "template-left-empty"],
)
def test_a_one_way_door_needs_a_filled_in_risk_section(body: str, problem: str | None) -> None:
    found = merge_risk.risk_problem(body)
    assert found is None if problem is None else problem in found


ONE_WAY, APPROVED = merge_risk.ONE_WAY_LABEL, merge_risk.APPROVED_LABEL


@pytest.mark.parametrize(
    ("judged_one_way", "labels", "body", "held"),
    [
        (False, set(), "", False),
        (True, set(), FILLED_RISK, True),
        (True, {ONE_WAY, APPROVED}, FILLED_RISK, False),
        (True, {ONE_WAY, APPROVED}, "", True),
        (False, {ONE_WAY}, FILLED_RISK, True),
        (False, {ONE_WAY, APPROVED}, FILLED_RISK, False),
    ],
    ids=[
        "two-way",
        "one-way-unapproved",
        "one-way-approved",
        "approved-without-risk",
        "labelled-by-the-classifier",
        "labelled-and-approved",
    ],
)
def test_a_one_way_door_is_held_until_brandon_approves_it_with_a_risk_section(
    judged_one_way: bool, labels: set[str], body: str, held: bool
) -> None:
    assert bool(merge_risk.gate(judged_one_way, labels, body)) is held
