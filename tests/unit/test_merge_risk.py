"""scripts/merge-risk: which pull requests are one-way doors, and what holds them."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping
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


def test_a_deleted_rule_matches_only_a_file_the_pull_request_deletes() -> None:
    rules = merge_risk.parse_rules("deleted tests/**  # 5 guardrail\n")
    edited = [merge_risk.Change("tests/unit/test_x.py", False)]
    deleted = [merge_risk.Change("tests/unit/test_x.py", True)]

    assert merge_risk.one_way_matches(edited, rules) == []
    assert [rule.trigger for _, rule in merge_risk.one_way_matches(deleted, rules)] == [5]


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


PYPROJECT = (REPO / "pyproject.toml").read_text(encoding="utf-8")
CODE = "x = 1\n"
CHANGED = "x = 2\n"
INSTALL_TEST = "from computer_history.stable.install import install\n\n\ndef test_it():\n    pass\n"
ROLLBACK_TEST = (
    "from computer_history.stable import (\n    capture_agent,\n    layout,\n)\n\n\n"
    "def test_it():\n    pass\n"
)
BASE_FILES = {
    "computer_history/sources/capture_spool/spool.py": CODE,
    "computer_history/sources/capture_spool/normalize.py": CODE,
    "capture-agent/Sources/CaptureAgent/SpoolWriter.swift": CODE,
    "capture-agent/Sources/CaptureAgent/AgentLifecycle.swift": CODE,
    "capture-agent/Tests/CaptureAgentTests/SpoolWriterTests.swift": CODE,
    "capture-agent/Tests/CaptureAgentTests/AgentLifecycleTests.swift": CODE,
    "capture-agent/scripts/install.sh": CODE,
    "capture-agent/scripts/build.sh": CODE,
    "computer_history/sources/activitywatch/__init__.py": CODE,
    "computer_history/sources/activitywatch/pull.py": CODE,
    "computer_history/synthetic/build.py": CODE,
    "computer_history/store/migrations/006_observation_lengths.sql": "CREATE TABLE t (x);\n",
    "computer_history/cli/agent_guard.py": CODE,
    "computer_history/cli/app.py": CODE,
    "computer_history/cli/install.py": CODE,
    "computer_history/cli/ingest.py": CODE,
    "computer_history/cli/status.py": CODE,
    "computer_history/cli/update.py": CODE,
    "computer_history/host/live.py": CODE,
    "computer_history/host/contract.py": CODE,
    "computer_history/stable/install.py": CODE,
    "computer_history/stable/launch_agents.py": CODE,
    "computer_history/stable/capture_agent.py": CODE,
    "computer_history/stable/updates/rolling_back.py": CODE,
    "computer_history/sources/ingest_health.py": CODE,
    "computer_history/status/report.py": CODE,
    "computer_history/watchdog/checks.py": CODE,
    "computer_history/store/observations.py": CODE,
    "computer_history/store/signals.py": CODE,
    "computer_history/stable/backups.py": CODE,
    "tests/unit/conftest.py": CODE,
    ".claude/hooks/guard-live-data.py": CODE,
    ".claude/hooks/shell_commands.py": CODE,
    ".github/workflows/ci.yml": CODE,
    ".github/workflows/fix-conflicts.yml": CODE,
    "docs/agents/checks.md": CODE,
    "docs/DESIGN.md": CODE,
    "history_mcp.py": CODE,
    "tests/aw_watchers.py": CODE,
    "tests/unit/test_aw_adapter.py": CODE,
    "tests/unit/test_ax_text.py": CODE,
    "tests/unit/test_guard_live_data.py": CODE,
    "tests/unit/test_agent_install_guard.py": CODE,
    "tests/unit/test_ingest_health.py": CODE,
    "tests/unit/test_install.py": INSTALL_TEST,
    "tests/unit/test_rollback_agent.py": ROLLBACK_TEST,
    "pyproject.toml": PYPROJECT,
}
MOVE = "moved to "

Edits = Mapping[str, str | None]


def edits(*paths: str, deleted: tuple[str, ...] = (), **moved: str) -> Edits:
    return {**dict.fromkeys(paths, CHANGED), **dict.fromkeys(deleted), **moved}


def pyproject(old: str, new: str) -> Edits:
    assert old in PYPROJECT
    return {"pyproject.toml": PYPROJECT.replace(old, new)}


REGRESSIONS: list[tuple[str, Edits, set[int]]] = [
    (
        "240-spool-deletion",
        edits(
            "computer_history/sources/capture_spool/spool.py",
            "capture-agent/Sources/CaptureAgent/SpoolWriter.swift",
            "capture-agent/Tests/CaptureAgentTests/SpoolWriterTests.swift",
            "tests/unit/test_ax_text.py",
        ),
        {2},
    ),
    (
        "199-rollback",
        edits(
            "computer_history/stable/updates/rolling_back.py",
            "computer_history/cli/update.py",
            "computer_history/stable/capture_agent.py",
            "computer_history/host/live.py",
            deleted=("tests/unit/test_rollback_agent.py",),
        ),
        {4, 5},
    ),
    (
        "226-hook-loosened",
        edits(
            ".claude/hooks/guard-live-data.py",
            ".claude/hooks/shell_commands.py",
            "docs/agents/checks.md",
            "tests/unit/test_guard_live_data.py",
        ),
        {5},
    ),
    (
        "183-workflow",
        edits(
            ".github/workflows/ci.yml",
            ".github/workflows/fix-conflicts.yml",
            "docs/agents/checks.md",
        ),
        {5},
    ),
    (
        "lossy-migration",
        {
            "computer_history/store/migrations/007_dedup.sql": (
                "-- keep one row per event\nDELETE FROM observations WHERE id > 1;\n"
            )
        },
        {1},
    ),
    (
        "applied-migration-edited",
        edits("computer_history/store/migrations/006_observation_lengths.sql"),
        {1},
    ),
    ("watchdog", edits("computer_history/watchdog/checks.py"), {3}),
    ("rollback-restore", edits("computer_history/stable/backups.py"), {4}),
    ("unit-conftest", edits("tests/unit/conftest.py"), {5}),
    ("pyright-config-file", {"pyrightconfig.json": '{"typeCheckingMode": "off"}\n'}, {5}),
    (
        "observations-rewritten-in-code",
        {
            "computer_history/store/observations.py": (
                'conn.execute("""\n    DELETE FROM\n        observations WHERE id = ?\n""")\n'
            )
        },
        {1},
    ),
    ("signing", edits("capture-agent/scripts/build.sh"), {3}),
    ("dependency-added", pyproject("dependencies = []", 'dependencies = ["requests>=2"]'), {6}),
    ("dependency-version", pyproject('"ruff==0.17.6"', '"ruff==0.18.0"'), {6}),
    ("ruff-rule-dropped", pyproject('"B", "RUF022"', '"RUF022"'), {5}),
    (
        "ruff-ignore-added",
        pyproject("[tool.ruff.lint]\n", '[tool.ruff.lint]\nignore = ["E501"]\n'),
        {5},
    ),
    (
        "pyright-relaxed",
        pyproject('typeCheckingMode = "standard"', 'typeCheckingMode = "basic"'),
        {5},
    ),
    (
        "test-moved-with-its-code",
        {
            **edits("computer_history/stable/install.py"),
            "tests/unit/test_install.py": f"{MOVE}tests/unit/test_install_flow.py",
        },
        {5},
    ),
    (
        "swift-test-deleted-with-its-code",
        edits(
            "capture-agent/Sources/CaptureAgent/AgentLifecycle.swift",
            deleted=("capture-agent/Tests/CaptureAgentTests/AgentLifecycleTests.swift",),
        ),
        {5},
    ),
    (
        "241-additive-afk",
        {
            **edits(
                "computer_history/sources/activitywatch/__init__.py",
                "computer_history/sources/activitywatch/pull.py",
                "computer_history/synthetic/build.py",
                "docs/DESIGN.md",
                "tests/aw_watchers.py",
                "tests/unit/test_aw_adapter.py",
            ),
            "computer_history/store/migrations/007_afk_state.sql": (
                "ALTER TABLE observations ADD COLUMN afk_state TEXT;\n"
                "CREATE INDEX observations_afk ON observations (afk_state);\n"
            ),
        },
        set(),
    ),
    (
        "242-relaunch",
        edits(
            "computer_history/cli/agent_guard.py",
            "computer_history/cli/app.py",
            "computer_history/cli/install.py",
            "computer_history/host/live.py",
            "computer_history/host/contract.py",
            "computer_history/stable/install.py",
            "computer_history/stable/launch_agents.py",
            "capture-agent/scripts/install.sh",
            "capture-agent/Sources/CaptureAgent/AgentLifecycle.swift",
            "tests/unit/test_agent_install_guard.py",
            "tests/unit/test_install.py",
        ),
        set(),
    ),
    (
        "214-health-helper",
        edits(
            "computer_history/sources/ingest_health.py",
            "computer_history/cli/ingest.py",
            "computer_history/cli/status.py",
            "computer_history/status/report.py",
            "tests/unit/test_ingest_health.py",
        ),
        set(),
    ),
    ("design-doc", edits("docs/DESIGN.md"), set()),
    (
        "signals-rebuilt-in-code",
        {"computer_history/store/signals.py": 'conn.execute("DELETE FROM signals")\n'},
        set(),
    ),
    ("test-deleted-alone", edits(deleted=("tests/unit/test_install.py",)), set()),
    (
        "test-moved-alone",
        {"tests/unit/test_install.py": f"{MOVE}tests/data/test_install.py"},
        set(),
    ),
    ("spool-reader-refactor", edits("computer_history/sources/capture_spool/normalize.py"), set()),
    ("245-mcp-deleted-left-to-the-classifier", edits(deleted=("history_mcp.py",)), set()),
    ("dependency-removed", pyproject(', "pyright==1.1.414"]', "]"), set()),
    ("ruff-rule-added", pyproject('"B", "RUF022"', '"B", "SIM", "RUF022"'), set()),
    (
        "pyright-tightened",
        pyproject('typeCheckingMode = "standard"', 'typeCheckingMode = "strict"'),
        set(),
    ),
    (
        "mutmut-edited",
        pyproject('also_copy = ["fixtures/"]', 'also_copy = ["fixtures/", "docs/"]'),
        set(),
    ),
]


def apply(cwd: Path, changes: Edits) -> None:
    for path, content in changes.items():
        if content is None:
            git(cwd, "rm", "-q", path)
        elif content.startswith(MOVE):
            (cwd / content.removeprefix(MOVE)).parent.mkdir(parents=True, exist_ok=True)
            git(cwd, "mv", path, content.removeprefix(MOVE))
        else:
            (cwd / path).parent.mkdir(parents=True, exist_ok=True)
            (cwd / path).write_text(content)


@pytest.mark.parametrize(
    ("changes", "expected"),
    [case[1:] for case in REGRESSIONS],
    ids=[case[0] for case in REGRESSIONS],
)
def test_past_pull_requests_get_the_door_the_narrowed_rules_give_them(
    tmp_path: Path, changes: Edits, expected: set[int]
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    write_rules(tmp_path, (REPO / merge_risk.RULES).read_text(encoding="utf-8"))
    apply(tmp_path, BASE_FILES)
    commit(tmp_path, "base")
    git(tmp_path, "checkout", "-q", "-b", "pr")
    apply(tmp_path, changes)
    commit(tmp_path, "change")

    lines = judge(tmp_path)

    assert lines[-1] == f"door={'one-way' if expected else 'two-way'}", lines
    assert {int(line[0]) for line in lines[:-1] if line[0].isdigit()} == expected, lines


@pytest.mark.parametrize(
    ("key", "old", "new", "loosened"),
    [
        ("tool.ruff.lint.select", ["E", "B"], ["E"], True),
        ("tool.ruff.lint.select", ["E"], ["E", "B"], False),
        ("tool.ruff.lint.ignore", None, ["E501"], True),
        ("tool.ruff.lint.per-file-ignores.tests/*", None, ["E501"], True),
        ("tool.pytest.ini_options.addopts", None, "-p no:warnings", True),
        ("tool.pytest.ini_options.markers", ["a"], ["a", "b"], False),
        ("tool.pyright.reportMissingImports", "error", "warning", True),
        ("tool.pyright.reportMissingImports", None, "none", True),
        ("tool.pyright.reportMissingImports", None, "error", False),
        ("tool.pytest.ini_options.python_files", None, ["nothing_*.py"], True),
        ("tool.pyright.executionEnvironments", None, [{"root": "x"}], True),
        ("tool.pyright.strictListInference", True, False, True),
        ("tool.pyright.strictListInference", False, True, False),
        ("tool.pyright.typeCheckingMode", "standard", "strict", False),
        ("tool.ruff.line-length", 100, 120, True),
        ("tool.pyright.strict", ["computer_history"], None, True),
    ],
)
def test_a_strictness_change_counts_as_loosening_unless_it_clearly_tightens(
    key: str, old: object, new: object, loosened: bool
) -> None:
    assert merge_risk.loosens(key, old, new) is loosened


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


ONE_WAY, APPROVED = merge_risk.ONE_WAY_LABEL, merge_risk.APPROVED_LABEL


def test_the_box_items_match_the_pull_request_template() -> None:
    box = merge_risk.decision_box(TEMPLATE.read_text(encoding="utf-8"))

    assert box is not None and box.one_way
    assert tuple(label for label, _ in merge_risk.box_items(box)) == merge_risk.BOX_LABELS


FILLED_BOX = """<!-- a note the template keeps -->
> \U0001f6aa **Needs your OK: one-way (spool deletion)**
> - **Decide:** Should ingest delete a spool file only when it is the file it read?
> - **Why you should care:** captured activity could vanish unread.
> - **If wrong:** a stretch of the day shows no window text.
> - **My call:** approve — the new tests failed before the fix.
> - **Undo:** revert and update.
>   Files deleted in between stay gone.
> - ✅ 270 Swift tests pass: Decide: not an item
> - ❌ the TLA+ model is unchecked
> - **Approve:** add `one-way-ok`

## What this does
"""
WRONG = "a stretch of the day shows no window text."
CALL = "approve — the new tests failed before the fix."
ORDER = "decision box: put the items in this order: " + ", ".join(merge_risk.BOX_ITEMS)
BAD_CALL = "'My call' must be approve or hold, then a reason"


@pytest.mark.parametrize(
    ("body", "problem"),
    [
        (FILLED_BOX, None),
        (FILLED_BOX.replace("\n", "\r\n"), None),
        (FILLED_BOX.replace("> ", ""), None),
        (FILLED_BOX.replace(CALL, "**hold** - the model check hasn't run"), None),
        (FILLED_BOX.replace(WRONG, "None of the callers change."), None),
        (re.sub(r"^> - ", "> 1. ", FILLED_BOX, flags=re.MULTILINE), None),
        ("## What this does\n- x\n", "doesn't open with a decision box"),
        (
            "✅ **Two-way, merges itself.** Blast: low (docs)\n",
            "opens with the two-way line, but this pull request is one-way",
        ),
        (FILLED_BOX.replace("(spool deletion)", "(<trigger name>)"), "names no trigger"),
        (
            FILLED_BOX.replace("> - **Undo:** revert and update.\n", ""),
            "'Undo' is missing",
        ),
        (
            FILLED_BOX.replace(
                "> - **If wrong:** a stretch of the day shows no window text.\n", ""
            ).replace("> - **Undo:**", f"> - **If wrong:** {WRONG}\n> - **Undo:**"),
            ORDER,
        ),
        (
            FILLED_BOX.replace(
                "> - **Decide:**", "> - **Why you should care:** x\n> - **Decide:**"
            ),
            "Why you should care appears more than once",
        ),
        *(
            (FILLED_BOX.replace(WRONG, value), "'If wrong' has no real content")
            for value in (
                "**None**",
                "TBD",
                "_None_",
                "`None`",
                "N/A",
                "",
                "<what you'd see>",
                "<what you'd see> mostly",
            )
        ),
        *(
            (FILLED_BOX.replace(CALL, value), BAD_CALL)
            for value in (
                "approve | hold — <one reason>",
                "approve / hold — <one reason>",
                "approve or hold — a reason",
                "approve — <one reason>",
                "hold",
                "approve —",
                "maybe — why",
            )
        ),
    ],
    ids=[
        "filled",
        "crlf",
        "not-quoted",
        "hold-in-bold",
        "sentence-starting-with-none",
        "numbered-items",
        "no-box",
        "two-way-line",
        "trigger-placeholder",
        "item-missing",
        "out-of-order",
        "twice",
        "bold-none",
        "tbd",
        "italic-none",
        "code-none",
        "n-a",
        "empty",
        "template-hint",
        "partial-template-hint",
        "call-template",
        "call-template-slash",
        "call-template-or",
        "call-reason-hint",
        "call-without-reason",
        "call-dash-only",
        "call-neither",
    ],
)
def test_a_one_way_door_needs_every_box_item_filled_in_in_order(
    body: str, problem: str | None
) -> None:
    found = merge_risk.gate(Door.ONE_WAY, {ONE_WAY, APPROVED}, body)
    assert found == [] if problem is None else any(problem in p for p in found), found


def test_the_untouched_template_leaves_the_box_empty() -> None:
    box = merge_risk.decision_box(TEMPLATE.read_text(encoding="utf-8"))
    assert box is not None
    assert len(merge_risk.box_problems(box)) == 1 + len(merge_risk.BOX_ITEMS)


@pytest.mark.parametrize(
    ("door", "labels", "body", "held"),
    [
        (Door.TWO_WAY, set(), "", False),
        (Door.ONE_WAY, set(), FILLED_BOX, True),
        (Door.ONE_WAY, {ONE_WAY, APPROVED}, FILLED_BOX, False),
        (Door.ONE_WAY, {ONE_WAY, APPROVED}, "", True),
        (Door.TWO_WAY, {ONE_WAY}, FILLED_BOX, True),
        (Door.TWO_WAY, {ONE_WAY, APPROVED}, FILLED_BOX, False),
    ],
    ids=[
        "two-way",
        "one-way-unapproved",
        "one-way-approved",
        "approved-without-box",
        "labelled-by-the-classifier",
        "labelled-and-approved",
    ],
)
def test_a_one_way_door_is_held_until_brandon_approves_it_with_a_decision_box(
    door: object, labels: set[str], body: str, held: bool
) -> None:
    assert bool(merge_risk.gate(door, labels, body)) is held
