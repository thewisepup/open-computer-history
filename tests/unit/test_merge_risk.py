"""scripts/merge-risk and door.yml: which pull requests are one-way doors, and what they get."""

from __future__ import annotations

import importlib.machinery
import importlib.util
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


ONE_WAY = merge_risk.ONE_WAY_LABEL
REASON = "5 guardrail: guard/hook.py (guard/**)"
HEADLINE = (
    "One-way door: auto-merge is off. Brandon merges this himself after reading the Risk section."
)


def test_a_two_way_door_gets_no_notice() -> None:
    assert merge_risk.notice(Door.TWO_WAY, [], set(), "") is None


def test_a_one_way_door_gets_a_notice_with_the_rules_that_matched() -> None:
    text = merge_risk.notice(Door.ONE_WAY, [REASON], set(), FILLED_RISK)

    assert text == f"{merge_risk.NOTICE_MARKER}\n{HEADLINE}\n\nWhy it's one-way:\n- `{REASON}`\n"


def test_an_incomplete_risk_section_is_listed_in_the_notice() -> None:
    text = merge_risk.notice(Door.ONE_WAY, [REASON], set(), "## What this does\n- x\n")

    assert text is not None
    assert text.endswith(
        "\nThe Risk section still needs:\n- the description has no '## Risk' section\n"
    )


def test_a_labelled_pull_request_stays_one_way_when_no_rule_matches() -> None:
    text = merge_risk.notice(Door.TWO_WAY, [], {ONE_WAY}, FILLED_RISK)

    assert text is not None
    assert f"- labelled `{ONE_WAY}`; no path rule matches" in text


def test_a_path_in_the_notice_cant_break_out_of_its_code_span() -> None:
    text = merge_risk.notice(Door.ONE_WAY, ["5 guardrail: a`b\n@c.py (**)"], set(), FILLED_RISK)

    assert text is not None
    assert "- `5 guardrail: a'b?@c.py (**)`\n" in text


def notice_cli(repo: Path, labels: str = "", body: str = "", head: str = "pr") -> tuple[int, str]:
    (repo / ".git" / "labels").write_text(labels)
    (repo / ".git" / "body").write_text(body)
    done = script(
        repo,
        *("notice", "--base", "main", "--head", head),
        *("--labels-file", str(repo / ".git" / "labels")),
        *("--body-file", str(repo / ".git" / "body")),
    )
    return done.returncode, done.stdout


@pytest.fixture
def ruled_repo(repo: Path) -> Path:
    write_rules(repo, "guard/**  # 5 guardrail\n")
    commit(repo, "base")
    git(repo, "checkout", "-q", "-b", "pr")
    return repo


def test_the_notice_command_passes_a_one_way_door_with_a_missing_risk_section(
    ruled_repo: Path,
) -> None:
    (ruled_repo / "guard" / "hook.py").write_text("x = 2\n")
    commit(ruled_repo, "change")

    code, out = notice_cli(ruled_repo)

    assert code == 0
    assert out.startswith(f"{merge_risk.NOTICE_MARKER}\n{HEADLINE}\n")
    assert f"- `{REASON}`" in out
    assert "- the description has no '## Risk' section" in out


def test_the_notice_command_prints_nothing_for_a_two_way_door(ruled_repo: Path) -> None:
    (ruled_repo / "notes.md").write_text("changed\n")
    commit(ruled_repo, "docs")

    assert notice_cli(ruled_repo) == (0, "")
    assert notice_cli(ruled_repo, labels=f"{ONE_WAY}\n")[1].startswith(merge_risk.NOTICE_MARKER)


def test_the_notice_command_fails_when_it_cant_judge_the_change(ruled_repo: Path) -> None:
    code, out = notice_cli(ruled_repo, head="no-such-ref")

    assert code == 2
    assert out == ""


WORKFLOWS = REPO / ".github" / "workflows"
DOOR_WORKFLOW = (WORKFLOWS / "door.yml").read_text(encoding="utf-8")


def steps(workflow: str) -> list[str]:
    return re.split(r"^ {6}- ", workflow, flags=re.MULTILINE)[1:]


def test_door_reruns_when_auto_merge_is_turned_on() -> None:
    types = re.search(r"pull_request_target:\n\s+types: \[(.*)\]", DOOR_WORKFLOW)

    assert types is not None
    assert "auto_merge_enabled" in [t.strip() for t in types[1].split(",")]


def test_door_turns_auto_merge_off_in_a_step_that_fails_the_job_if_it_cant() -> None:
    disable = [step for step in steps(DOOR_WORKFLOW) if "--disable-auto" in step]

    assert len(disable) == 1
    assert "if: steps.judge.outputs.one_way == 'yes'" in disable[0]
    assert "continue-on-error" not in disable[0]
    assert not re.search(r"--disable-auto.*\|\|", disable[0])
    assert '[ "$(armed)" = false ]' in disable[0]


def test_door_checks_out_the_base_so_no_pull_request_code_runs_with_its_token() -> None:
    checkout = steps(DOOR_WORKFLOW)[0]

    assert "ref: ${{ github.event.pull_request.base.ref }}" in checkout
    assert "persist-credentials: false" in checkout


def test_door_finds_its_own_comment_by_the_marker_the_script_writes() -> None:
    post = [step for step in steps(DOOR_WORKFLOW) if "issues/comments/" in step]

    assert len(post) == 1
    assert f'startswith("{merge_risk.NOTICE_MARKER}")' in post[0]


@pytest.mark.parametrize("workflow", sorted(p.name for p in WORKFLOWS.glob("*.yml")))
def test_no_workflow_turns_auto_merge_on_or_removes_the_one_way_label(workflow: str) -> None:
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8")

    for merge in re.findall(r"gh pr merge[^\n]*", text):
        assert "--disable-auto" in merge, merge
    assert f"labels/{ONE_WAY}" not in text
    assert "--remove-label" not in text
