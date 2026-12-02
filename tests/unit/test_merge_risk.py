"""scripts/merge-risk: which pull requests are one-way doors, and what holds them."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "merge-risk"
TEMPLATE = REPO / ".github" / "pull_request_template.md"


def load_script() -> ModuleType:
    loader = importlib.machinery.SourceFileLoader("merge_risk", str(SCRIPT))
    spec = importlib.util.spec_from_loader("merge_risk", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["merge_risk"] = module
    loader.exec_module(module)
    return module


merge_risk = load_script()
Door = merge_risk.Door
RULES = merge_risk.parse_rules((REPO / merge_risk.RULES).read_text(encoding="utf-8"))


def triggers(*paths: str, deleted: tuple[str, ...] = ()) -> set[int]:
    changes = [merge_risk.Change(p, False) for p in paths]
    changes += [merge_risk.Change(p, True) for p in deleted]
    return {rule.trigger for _, rule in merge_risk.one_way_matches(changes, RULES)}


@pytest.mark.parametrize(
    ("glob", "path", "matched"),
    [
        ("computer_history/stable/**", "computer_history/stable/updates/swapping.py", True),
        ("computer_history/stable/**", "computer_history/stable.py", False),
        ("docs/agents/merge-risk*", "docs/agents/merge-risk-paths.txt", True),
        ("docs/agents/merge-risk*", "docs/agents/merge-risk/notes.md", False),
        ("**/.env*", ".env.production.local", True),
        ("**/.env*", "capture-agent/.env", True),
        ("**/.env*", "docs/not.env", False),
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
        ((".github/CODEOWNERS",), {5}),
        (("docs/agents/merge-risk-paths.txt",), {5}),
        (("pyproject.toml", "capture-agent/.env.local"), {6}),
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
        "github-folder",
        "rules",
        "dependencies-and-secrets",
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


def test_every_rule_is_tagged_with_its_trigger_number_and_name() -> None:
    assert {(rule.trigger, rule.name) for rule in RULES} >= {(5, "guardrail")}
    with pytest.raises(ValueError, match="line 2"):
        merge_risk.parse_rules("# a comment\ncomputer_history/x.py\n")


def test_a_rename_counts_its_old_path_as_deleted() -> None:
    output = "R090\0computer_history/stable/gate.py\0computer_history/gate.py\0D\0tests/x.py\0"
    assert merge_risk.parse_name_status(output) == [
        merge_risk.Change("computer_history/stable/gate.py", True),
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


def script(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=cwd,
        env=own_repo_env(),
        capture_output=True,
        text=True,
    )


def judge(cwd: Path) -> list[str]:
    done = script(cwd, "judge", "--base", "main", "--head", "pr")
    assert done.returncode == 0, done.stderr
    return done.stdout.splitlines()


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


@pytest.mark.parametrize(
    ("moved", "to"),
    [("tests/unit/test_x.py", "scratch/test_x.py"), ("tests/unit/test_x.py", "tests/test_x.py")],
    ids=["out-of-tests", "within-tests"],
)
def test_moving_a_test_counts_as_deleting_it(repo: Path, moved: str, to: str) -> None:
    write_rules(repo, "deleted tests/**  # 5 guardrail\n")
    (repo / moved).parent.mkdir(parents=True)
    (repo / moved).write_text("def test_x():\n    assert True\n" * 5)
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "pr")
    (repo / to).parent.mkdir(parents=True, exist_ok=True)
    git(repo, "mv", moved, to)
    commit(repo, "move")

    assert judge(repo) == [f"5 guardrail: {moved} (tests/**)", "door=one-way"]


def bot_comments(repo: Path, *bodies: str) -> Path:
    path = repo / ".git" / f"comments-{len(list((repo / '.git').glob('comments-*')))}"
    path.write_text("".join(json.dumps(body) + "\n" for body in bodies))
    return path


def record(repo: Path) -> str:
    done = script(repo, "record", "--base", "main", "--head", "pr")
    assert done.returncode == 0, done.stderr
    return done.stdout


def approved(repo: Path, comments: Path) -> bool:
    done = script(
        repo, "approved", "--base", "main", "--head", "pr", "--comments-file", str(comments)
    )
    assert done.returncode in (0, 1), done.stderr
    return done.returncode == 0


@pytest.fixture
def approved_pr(repo: Path) -> tuple[Path, Path]:
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "pr")
    (repo / "guard" / "hook.py").write_text("x = 2\n")
    commit(repo, "change")
    comments = bot_comments(repo, "looks good", record(repo))
    return repo, comments


def test_one_way_ok_covers_the_change_it_was_recorded_for(approved_pr: tuple[Path, Path]) -> None:
    repo, comments = approved_pr
    assert approved(repo, comments)


def test_a_merge_of_main_keeps_one_way_ok(approved_pr: tuple[Path, Path]) -> None:
    repo, comments = approved_pr
    git(repo, "checkout", "-q", "main")
    (repo / "notes.md").write_text("main moved on\n")
    commit(repo, "main moves")
    git(repo, "checkout", "-q", "pr")
    git(repo, "merge", "-q", "--no-edit", "main")

    assert approved(repo, comments)


def test_a_force_push_of_the_same_change_keeps_one_way_ok(approved_pr: tuple[Path, Path]) -> None:
    repo, comments = approved_pr
    git(repo, "commit", "-q", "--amend", "-m", "reworded")

    assert approved(repo, comments)


def test_a_push_that_changes_the_change_loses_one_way_ok(approved_pr: tuple[Path, Path]) -> None:
    repo, comments = approved_pr
    (repo / "guard" / "hook.py").write_text("x = 3\n")
    commit(repo, "more")

    assert not approved(repo, comments)


def test_one_way_ok_without_a_record_or_with_a_stale_one_is_not_approval(
    approved_pr: tuple[Path, Path],
) -> None:
    repo, comments = approved_pr
    current = comments.read_text()
    stale = merge_risk.approval_comment("0" * 40)

    assert not approved(repo, bot_comments(repo, "looks good"))
    assert not approved(repo, bot_comments(repo, json.loads(current.split("\n")[1]), stale))


def test_a_comment_that_only_quotes_an_approval_record_is_not_one(repo: Path) -> None:
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "pr")
    (repo / "guard" / "hook.py").write_text("x = 2\n")
    commit(repo, "change")
    quoted = f"Conflict fixer: the tests printed\n```\n{record(repo)}\n```"

    assert not approved(repo, bot_comments(repo, quoted))
    assert approved(repo, bot_comments(repo, quoted, record(repo)))


def test_a_clean_merge_of_main_near_the_change_keeps_one_way_ok(repo: Path) -> None:
    lines = [f"line {n}\n" for n in range(1, 13)]
    (repo / "code.py").write_text("".join(lines))
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "pr")
    (repo / "code.py").write_text("".join(lines[:4] + ["line 5 on the branch\n"] + lines[5:]))
    commit(repo, "change line 5")
    comments = bot_comments(repo, record(repo))
    git(repo, "checkout", "-q", "main")
    (repo / "code.py").write_text("".join(lines[:7] + ["line 8 on main\n"] + lines[8:]))
    commit(repo, "change line 8")
    git(repo, "checkout", "-q", "pr")
    git(repo, "merge", "-q", "--no-edit", "main")

    assert (repo / "code.py").read_text().count("on ") == 2
    assert approved(repo, comments)


def test_the_risk_items_match_the_pull_request_template() -> None:
    template = TEMPLATE.read_text(encoding="utf-8")
    risk = template[template.index("## Risk") : template.index("## Testing")]
    assert tuple(re.findall(r"^- (.+?):$", risk, re.MULTILINE)) == merge_risk.RISK_ITEMS


FILLED_RISK = """## Risk
- Why you're reading this: touches the spool handoff (trigger 2).
- **What could go wrong**: a spool record is lost.
- Why we think it won't: the handoff tests pass.
- Not proven: None.
- How you’d notice: status shows a gap.
- How to undo: revert, then rebuild-signals.
  - nothing else is left behind
- Merge-conflict resolution: None

## Testing
"""
WRONG = "a spool record is lost."


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        (FILLED_RISK, None),
        (FILLED_RISK.replace("\n", "\r\n"), None),
        (FILLED_RISK.replace("Not proven: None.", "**Not proven:** _None_"), None),
        ("## What this does\n- x\n", "no '## Risk' section"),
        ("## Risk\n\nNone: two-way door\n\n## Testing\n", "'Why you're reading this' is missing"),
        (
            FILLED_RISK.replace("- How to undo: revert, then rebuild-signals.\n", ""),
            "'How to undo' is missing",
        ),
        *(
            (FILLED_RISK.replace(WRONG, value), "'What could go wrong' has no real content")
            for value in ("**None**", "TBD", "_None_", "`None`", "N/A", "", "**None.**")
        ),
        (FILLED_RISK.replace("Not proven: None.", "Not proven: TBD"), "'Not proven' has no real"),
        (FILLED_RISK.replace(WRONG, "None of the callers change; tests cover it."), None),
        (re.sub(r"^- ", "1. ", FILLED_RISK, flags=re.MULTILINE), None),
        (
            FILLED_RISK.replace(
                "the handoff tests pass.", "the handoff tests pass:\n  ```\n## 3 passed\n  ```"
            ),
            None,
        ),
    ],
    ids=[
        "filled",
        "crlf",
        "optional-none-in-markup",
        "no-section",
        "whole-section-none",
        "item-missing",
        "bold-none",
        "tbd",
        "italic-none",
        "code-none",
        "n-a",
        "empty",
        "bold-none-with-period",
        "optional-tbd",
        "sentence-starting-with-none",
        "numbered-items",
        "heading-inside-a-code-fence",
    ],
)
def test_a_one_way_door_needs_every_risk_item_filled_in(body: str, problem: str | None) -> None:
    found = merge_risk.risk_problems(body)
    assert found == [] if problem is None else any(problem in p for p in found), found


def test_the_untouched_template_leaves_every_risk_item_empty() -> None:
    found = merge_risk.risk_problems(TEMPLATE.read_text(encoding="utf-8"))
    assert len(found) == len(merge_risk.RISK_ITEMS)


ONE_WAY, APPROVED = merge_risk.ONE_WAY_LABEL, merge_risk.APPROVED_LABEL


@pytest.mark.parametrize(
    ("door", "labels", "body", "held"),
    [
        (Door.TWO_WAY, set(), "", False),
        (Door.ONE_WAY, set(), FILLED_RISK, True),
        (Door.ONE_WAY, {ONE_WAY, APPROVED}, FILLED_RISK, False),
        (Door.ONE_WAY, {ONE_WAY, APPROVED}, "", True),
        (Door.TWO_WAY, {ONE_WAY}, FILLED_RISK, True),
        (Door.TWO_WAY, {ONE_WAY, APPROVED}, FILLED_RISK, False),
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
    door: object, labels: set[str], body: str, held: bool
) -> None:
    assert bool(merge_risk.gate(door, labels, body)) is held
