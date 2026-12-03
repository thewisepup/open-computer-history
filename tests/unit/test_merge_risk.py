"""scripts/merge-risk and door.yml: which pull requests are one-way doors, and what they get."""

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
Trigger = merge_risk.Trigger
Approval = merge_risk.Approval
RULES_TEXT = (REPO / merge_risk.RULES).read_text(encoding="utf-8")
RULES = merge_risk.parse_rules(RULES_TEXT)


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
    assert [rule.trigger for _, rule in merge_risk.one_way_matches(deleted, rules)] == [
        Trigger.GUARDRAIL
    ]


def test_every_rule_names_a_trigger_the_script_defines() -> None:
    tags = re.findall(r"#\s*([1-7] \S.*?)\s*$", RULES_TEXT, re.MULTILINE)

    assert tags
    assert set(tags) <= {str(trigger) for trigger in Trigger}
    assert {rule.trigger for rule in RULES} >= {Trigger.GUARDRAIL, Trigger.OUTSIDE_CALLERS}


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("# a comment\ncomputer_history/x.py\n", "line 2: end the rule"),
        ("computer_history/x.py  # 5 nonsense\n", "line 1: '5 nonsense' is not a trigger"),
        ("computer_history/x.py  # 4 guardrail\n", "line 1: '4 guardrail' is not a trigger"),
    ],
)
def test_a_rule_without_a_known_trigger_is_refused(text: str, problem: str) -> None:
    with pytest.raises(ValueError, match=problem):
        merge_risk.parse_rules(text)


def test_a_rename_counts_its_old_path_as_deleted() -> None:
    output = "R090\0computer_history/stable/gate.py\0computer_history/gate.py\0D\0tests/x.py\0"
    assert merge_risk.parse_name_status(output) == [
        merge_risk.Change("computer_history/stable/gate.py", True, "computer_history/gate.py"),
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
RULE_TEST = "from computer_history.scrub.old_rule import x\n\n\ndef test_it():\n    pass\n"
SKIPPED = "@pytest.mark." + "skip"
PYTEST = "pytest" + "."
TEST = "def test_it():\n    pass\n"
CI = "jobs:\n  unit:\n    steps:\n      - run: pytest tests/unit\n      - run: pyright\n"
HOOK = "#!/bin/sh\nruff check\npytest tests/unit\n"
INSERT = 'INSERT = "INSERT INTO observations (source, payload) VALUES (?, ?)"\n'
INTERFACE = '{"mcp_tools": [], "rest_routes": []}\n'
SPACED_WORKFLOW = ".github/workflows/my ci.yml"
ACCENTED_WORKFLOW = ".github/workflows/vérifier.yml"
QUOTED_WORKFLOW = '.github/workflows/a"b.yml'


def doc(name: str) -> str:
    """A Markdown file in the temp repo, named so test_ci_changes doesn't take it for a read."""
    return f"{name}.md"


BASE_FILES = {
    "computer_history/sources/capture_spool/spool.py": CODE,
    "computer_history/sources/capture_spool/normalize.py": CODE,
    "computer_history/sources/commit.py": CODE,
    "computer_history/sources/backfill.py": CODE,
    "computer_history/sources/projection.py": CODE,
    "computer_history/logs/__init__.py": CODE,
    "computer_history/logs/fields.py": CODE,
    "computer_history/scrub/old_rule.py": CODE,
    "capture-agent/Sources/CaptureAgent/SpoolWriter.swift": CODE,
    "capture-agent/Sources/CaptureAgent/AgentLifecycle.swift": CODE,
    "capture-agent/Sources/CaptureAgent/Denylist.swift": CODE,
    "capture-agent/Tests/CaptureAgentTests/SpoolWriterTests.swift": CODE,
    "capture-agent/Tests/CaptureAgentTests/DenylistTests.swift": CODE,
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
    "computer_history/stable/updates/swapping.py": CODE,
    "computer_history/sources/ingest_health.py": CODE,
    "computer_history/status/report.py": CODE,
    "computer_history/watchdog/checks.py": CODE,
    "computer_history/store/observations.py": INSERT,
    "computer_history/store/signals.py": CODE,
    "computer_history/stable/backups.py": CODE,
    "tests/conftest.py": CODE,
    "tests/live_data_guard.py": CODE,
    "tests/unit/conftest.py": CODE,
    ".claude/hooks/guard-live-data.py": CODE,
    ".claude/hooks/shell_commands.py": CODE,
    ".githooks/pre-commit": HOOK,
    ".github/workflows/ci.yml": CI,
    ".github/workflows/door.yml": CODE,
    ".github/workflows/fix-conflicts.yml": CODE,
    "docs/agents/checks.md": CODE,
    "docs/agents/public-interface.json": INTERFACE,
    "docs/DESIGN.md": CODE,
    doc("docs/PRD"): CODE,
    doc("docs/milestones"): CODE,
    doc("GLOSSARY"): CODE,
    doc("CODING_STANDARDS"): CODE,
    "history_mcp.py": CODE,
    "tests/aw_watchers.py": CODE,
    "tests/unit/test_aw_adapter.py": CODE,
    "tests/unit/test_ax_text.py": CODE,
    "tests/unit/test_backfill.py": CODE,
    "tests/unit/test_rebuild.py": CODE,
    "tests/unit/test_standards.py": CODE,
    "tests/unit/test_guard_live_data.py": CODE,
    "tests/unit/test_agent_install_guard.py": CODE,
    "tests/unit/test_ingest_health.py": CODE,
    "tests/unit/test_install.py": INSTALL_TEST,
    "tests/unit/test_old_rule.py": RULE_TEST,
    "tests/unit/test_rollback_agent.py": ROLLBACK_TEST,
    "tests/unit/test_update.py": CODE,
    "computer_history/stable/gate.py": CODE,
    "scripts/ci-changes": CODE,
    "scripts/pr-files": CODE,
    SPACED_WORKFLOW: CI,
    ACCENTED_WORKFLOW: CI,
    QUOTED_WORKFLOW: CI,
    "pyproject.toml": PYPROJECT,
}
MOVE = "moved to "
CHMOD = "mode "

Edits = Mapping[str, str | None]


def edits(*paths: str, deleted: tuple[str, ...] = (), **moved: str) -> Edits:
    return {**dict.fromkeys(paths, CHANGED), **dict.fromkeys(deleted), **moved}


def replaced(path: str, text: str, old: str, new: str) -> Edits:
    assert old in text
    return {path: text.replace(old, new)}


def pyproject(old: str, new: str) -> Edits:
    return replaced("pyproject.toml", PYPROJECT, old, new)


def ci(old: str, new: str) -> Edits:
    return replaced(".github/workflows/ci.yml", CI, old, new)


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
        "199-rollback-and-a-test-deleted-alone",
        edits(
            "computer_history/stable/updates/rolling_back.py",
            "computer_history/cli/update.py",
            "computer_history/stable/capture_agent.py",
            "computer_history/host/live.py",
            deleted=("tests/unit/test_rollback_agent.py",),
        ),
        {5},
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
    (
        "241-observations-column",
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
        {1},
    ),
    (
        "observations-rewritten-in-code",
        {
            "computer_history/store/observations.py": (
                'conn.execute("""\n    DELETE FROM\n        observations WHERE id = ?\n""")\n'
            )
        },
        {1},
    ),
    (
        "observations-insert-changed",
        replaced("computer_history/store/observations.py", INSERT, "payload)", "payload, afk)"),
        {1},
    ),
    ("watchdog", edits("computer_history/watchdog/checks.py"), {3}),
    ("signing", edits("capture-agent/scripts/build.sh"), {3}),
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
        {3},
    ),
    ("door-workflow", edits(".github/workflows/door.yml"), {5}),
    ("live-data-guard", edits("tests/live_data_guard.py"), {5}),
    ("live-data-guard-wiring", edits("tests/conftest.py"), {5}),
    ("unit-conftest-line-changed", edits("tests/unit/conftest.py"), {5}),
    ("pyright-config-file", {"pyrightconfig.json": '{"typeCheckingMode": "off"}\n'}, {5}),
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
    ("ci-step-removed", ci("      - run: pyright\n", ""), {5}),
    ("ci-step-softened", ci("pyright\n", "pyright\n        continue-on-error: true\n"), {5}),
    (
        "ci-secret-added",
        ci("pyright\n", "pyright\n      - run: deploy\n        env: {T: ${{ secrets.T }}}\n"),
        {6},
    ),
    ("hook-deleted", edits(deleted=(".githooks/pre-commit",)), {5}),
    ("hook-line-removed", replaced(".githooks/pre-commit", HOOK, "pytest tests/unit\n", ""), {5}),
    ("hook-made-unexecutable", {".githooks/pre-commit": f"{CHMOD}644"}, {5}),
    (
        "hook-shebang-changed",
        replaced(".githooks/pre-commit", HOOK, "/bin/sh", "/usr/bin/true"),
        {5},
    ),
    ("hook-exits-early", replaced(".githooks/pre-commit", HOOK, "sh\n", "sh\nexit 0\n"), {5}),
    ("hook-moved-aside", {".githooks/pre-commit": f"{MOVE}.githooks/off/pre-commit"}, {5}),
    ("hook-renamed", {".githooks/pre-commit": f"{MOVE}.githooks/pre-commit.off"}, {5}),
    (
        "workflow-renamed-off",
        {".github/workflows/ci.yml": f"{MOVE}.github/workflows/ci.yml.off"},
        {5},
    ),
    ("workflow-moved-out", {".github/workflows/ci.yml": f"{MOVE}docs/ci.yml"}, {5}),
    (
        "workflow-moved-to-a-subfolder",
        {".github/workflows/ci.yml": f"{MOVE}.github/workflows/off/ci.yml"},
        {5},
    ),
    ("conftest-renamed-off", {"tests/unit/conftest.py": f"{MOVE}tests/unit/conftest_off.py"}, {5}),
    *(
        (f"step-removed-from-{name}", replaced(path, CI, "      - run: pyright\n", ""), {5})
        for name, path in (
            ("a-spaced-workflow", SPACED_WORKFLOW),
            ("an-accented-workflow", ACCENTED_WORKFLOW),
            ("a-quoted-workflow", QUOTED_WORKFLOW),
        )
    ),
    *(
        (f"test-skipped-{name}", {"tests/unit/test_ax_text.py": text}, {5})
        for name, text in (
            ("by-skipif", f"import pytest\n\n\n@{PYTEST}mark.skipif(True, reason='x')\n{TEST}"),
            ("for-the-module", f"import pytest\n\npytestmark = {PYTEST}mark.skip\n\n\n{TEST}"),
            ("in-its-body", f"import pytest\n\n\ndef test_it():\n    {PYTEST}skip('later')\n"),
        )
    ),
    (
        "pyright-report-added-as-warning",
        pyproject("strict = [", 'reportMissingImports = "warning"\nstrict = ['),
        {5},
    ),
    ("release-gate", edits("computer_history/stable/gate.py"), {5}),
    ("ci-job-selection", edits("scripts/ci-changes", "scripts/pr-files"), {5}),
    ("test-deleted-alone", edits(deleted=("tests/unit/test_install.py",)), {5}),
    (
        "test-deleted-while-its-code-changes",
        edits("computer_history/stable/install.py", deleted=("tests/unit/test_install.py",)),
        {5},
    ),
    (
        "swift-test-deleted-alone",
        edits(deleted=("capture-agent/Tests/CaptureAgentTests/DenylistTests.swift",)),
        {5},
    ),
    (
        "test-moved-out-of-the-suite",
        {"tests/unit/test_install.py": f"{MOVE}tests/perf/test_install.py"},
        {5},
    ),
    (
        "test-skipped",
        {"tests/unit/test_ax_text.py": f"import pytest\n\n\n{SKIPPED}\ndef test_it():\n    pass\n"},
        {5},
    ),
    (
        "public-interface-changed",
        replaced("docs/agents/public-interface.json", INTERFACE, "[]}", '[{"path": "/x"}]}'),
        {7},
    ),
    (
        "245-mcp-deleted-with-its-snapshot",
        {
            **edits(deleted=("history_mcp.py",)),
            **replaced("docs/agents/public-interface.json", INTERFACE, "[],", '[{"name": "x"}],'),
        },
        {7},
    ),
    (
        "311-docs-only",
        edits(doc("GLOSSARY"), "docs/DESIGN.md", doc("docs/PRD"), doc("docs/milestones")),
        set(),
    ),
    (
        "302-logs-refactor",
        {
            **edits(
                doc("CODING_STANDARDS"),
                "computer_history/logs/__init__.py",
                "computer_history/logs/fields.py",
                "computer_history/sources/backfill.py",
                "computer_history/sources/projection.py",
                "tests/unit/test_backfill.py",
                "tests/unit/test_rebuild.py",
                "tests/unit/test_standards.py",
            ),
            "computer_history/logs/units.py": CODE,
        },
        set(),
    ),
    ("303-commit-field-dropped", edits("computer_history/sources/commit.py"), set()),
    (
        "stable-updates-changed",
        edits(
            "computer_history/stable/updates/rolling_back.py",
            "computer_history/stable/updates/swapping.py",
            "computer_history/stable/backups.py",
            "computer_history/cli/update.py",
            "tests/unit/test_update.py",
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
    (
        "derived-table-added",
        {"computer_history/store/migrations/007_labels.sql": "CREATE TABLE labels (x);\n"},
        set(),
    ),
    (
        "signals-rebuilt-in-code",
        {"computer_history/store/signals.py": 'conn.execute("DELETE FROM signals")\n'},
        set(),
    ),
    ("ci-step-added", ci("pyright\n", "pyright\n      - run: ruff check\n"), set()),
    ("workflow-renamed", {".github/workflows/ci.yml": f"{MOVE}.github/workflows/tests.yml"}, set()),
    (
        "pyright-report-added-as-error",
        pyproject("strict = [", 'reportMissingImports = "error"\nstrict = ['),
        set(),
    ),
    ("hook-line-added", replaced(".githooks/pre-commit", HOOK, "unit\n", "unit\npyright\n"), set()),
    (
        "unit-conftest-fixture-added",
        {"tests/unit/conftest.py": f"{CODE}\n\ndef fixture():\n    pass\n"},
        set(),
    ),
    (
        "test-deleted-with-its-code",
        edits(deleted=("computer_history/scrub/old_rule.py", "tests/unit/test_old_rule.py")),
        set(),
    ),
    (
        "swift-test-deleted-with-its-code",
        edits(
            deleted=(
                "capture-agent/Sources/CaptureAgent/Denylist.swift",
                "capture-agent/Tests/CaptureAgentTests/DenylistTests.swift",
            )
        ),
        set(),
    ),
    (
        "test-moved-with-its-code",
        {
            **edits("computer_history/stable/install.py"),
            "tests/unit/test_install.py": f"{MOVE}tests/unit/test_install_flow.py",
        },
        set(),
    ),
    (
        "test-moved-alone",
        {"tests/unit/test_install.py": f"{MOVE}tests/data/test_install.py"},
        set(),
    ),
    ("spool-reader-refactor", edits("computer_history/sources/capture_spool/normalize.py"), set()),
    ("dependency-added", pyproject("dependencies = []", 'dependencies = ["requests>=2"]'), set()),
    ("dependency-bumped", pyproject('"ruff==0.17.6"', '"ruff==0.18.0"'), set()),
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
        elif content.startswith(CHMOD):
            (cwd / path).chmod(int(content.removeprefix(CHMOD), 8))
        else:
            (cwd / path).parent.mkdir(parents=True, exist_ok=True)
            (cwd / path).write_text(content)
            if path.startswith(merge_risk.HOOKS):
                (cwd / path).chmod(0o755)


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
        ("tool.pyright.reportMissingImports", None, "warning", True),
        ("tool.pyright.reportMissingImports", None, "information", True),
        ("tool.pyright.reportMissingImports", None, True, False),
        ("tool.pyright.strictListInference", None, False, True),
        ("tool.pyright.typeCheckingMode", None, "off", True),
        ("tool.pyright.typeCheckingMode", None, "basic", True),
        ("tool.pyright.typeCheckingMode", None, "standard", True),
        ("tool.pyright.typeCheckingMode", None, "strict", False),
    ],
)
def test_a_strictness_change_counts_as_loosening_unless_it_clearly_tightens(
    key: str, old: object, new: object, loosened: bool
) -> None:
    assert merge_risk.loosens(key, old, new) is loosened


ONE_WAY = merge_risk.ONE_WAY_LABEL
REASON = "5 guardrail: guard/hook.py (guard/**)"
HEADLINE = (
    "One-way door: auto-merge is off. Brandon reads the decision box, then merges this himself"
    " or approves it with `gh pr edit <number> --add-label approved`, and it merges itself once"
    " CI is green."
)
NO_BOX = "the description doesn't open with a decision box"


def box_gaps(body: str) -> list[str]:
    """What door's notice lists as missing from a one-way pull request's decision box."""
    text = merge_risk.notice(Door.ONE_WAY, [REASON], {ONE_WAY}, body)
    assert text is not None
    _, _, gaps = text.partition("\nThe decision box still needs:\n")
    return [line.removeprefix("- ") for line in gaps.splitlines()]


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
> - **Approve:** merge it yourself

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
    found = box_gaps(body)
    assert found == [] if problem is None else any(problem in p for p in found), found


def test_the_untouched_template_leaves_the_box_empty() -> None:
    box = merge_risk.decision_box(TEMPLATE.read_text(encoding="utf-8"))
    assert box is not None
    assert len(merge_risk.box_problems(box)) == 1 + len(merge_risk.BOX_ITEMS)


def test_a_two_way_door_gets_no_notice() -> None:
    assert merge_risk.notice(Door.TWO_WAY, [], set(), "") is None


def test_a_one_way_door_gets_a_notice_with_the_rules_that_matched() -> None:
    text = merge_risk.notice(Door.ONE_WAY, [REASON], set(), FILLED_BOX)

    assert text == f"{merge_risk.NOTICE_MARKER}\n{HEADLINE}\n\nWhy it's one-way:\n- `{REASON}`\n"


def test_a_missing_decision_box_is_listed_in_the_notice() -> None:
    assert box_gaps("## What this does\n- x\n") == [
        f"{NO_BOX} ('Needs your OK: one-way (<trigger>)', docs/agents/pull-requests.md)"
    ]


def test_a_two_way_line_on_a_one_way_pull_request_is_listed_in_the_notice() -> None:
    assert box_gaps("Two-way, merges itself. Blast: low\n") == [
        "the description opens with the two-way line, but this pull request is one-way"
    ]


def test_a_labelled_pull_request_stays_one_way_when_no_rule_matches() -> None:
    text = merge_risk.notice(Door.TWO_WAY, [], {ONE_WAY}, FILLED_BOX)

    assert text is not None
    assert f"- labelled `{ONE_WAY}`; no path rule matches" in text


def test_a_path_in_the_notice_cant_break_out_of_its_code_span() -> None:
    text = merge_risk.notice(Door.ONE_WAY, ["5 guardrail: a`b\n@c.py (**)"], set(), FILLED_BOX)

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


def test_the_notice_command_passes_a_one_way_door_with_no_decision_box(
    ruled_repo: Path,
) -> None:
    (ruled_repo / "guard" / "hook.py").write_text("x = 2\n")
    commit(ruled_repo, "change")

    code, out = notice_cli(ruled_repo)

    assert code == 0
    assert out.startswith(f"{merge_risk.NOTICE_MARKER}\n{HEADLINE}\n")
    assert f"- `{REASON}`" in out
    assert f"- {NO_BOX}" in out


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
    assert disable[0].rstrip().endswith('[ "$(armed)" = false ]')


def test_door_checks_out_the_base_so_no_pull_request_code_runs_with_its_token() -> None:
    checkout = steps(DOOR_WORKFLOW)[0]

    assert "ref: ${{ github.event.pull_request.base.ref }}" in checkout
    assert "persist-credentials: false" in checkout


def test_door_finds_its_own_comment_by_the_marker_the_script_writes() -> None:
    post = [step for step in steps(DOOR_WORKFLOW) if "issues/comments/" in step]

    assert len(post) == 1
    assert f'startswith("{merge_risk.NOTICE_MARKER}")' in post[0]


@pytest.mark.parametrize("workflow", sorted(p.name for p in WORKFLOWS.glob("*.yml")))
def test_only_an_approval_turns_auto_merge_on_and_nothing_removes_the_one_way_label(
    workflow: str,
) -> None:
    text = (WORKFLOWS / workflow).read_text(encoding="utf-8")
    arming = [step for step in steps(text) if "--auto " in step or step.rstrip().endswith("--auto")]

    for merge in re.findall(r"gh pr merge[^\n]*", text):
        assert "--disable-auto" in merge or (workflow == "door.yml" and arming), merge
    if workflow == "door.yml":
        assert len(arming) == 1
        assert "if: steps.approval.outputs.approval == 'approved'" in arming[0]
        assert "--match-head-commit" in arming[0]
    else:
        assert arming == []
    assert f"labels/{ONE_WAY}" not in text
    assert "--remove-label" not in text


SHA = "a" * 40
OTHER = "b" * 40
OWNER = "thewisepup"
LABELLED = "2026-12-01T09:00:00Z"
WHEN = "2026-12-01T10:00:00Z"
ApprovedBy = merge_risk.ApprovedBy


def bot_comment(
    body: str, user: str = "github-actions[bot]", edited: bool = False, at: str = WHEN
) -> dict[str, object]:
    return {
        "user": user,
        "body": body,
        "created_at": at,
        "updated_at": "2026-12-01T23:00:00Z" if edited else at,
    }


def labelled(actor: str = OWNER, at: str = LABELLED) -> dict[str, object]:
    return {"event": "labeled", "label": "approved", "actor": actor, "created_at": at}


def marker(sha: str = SHA, by: object = ApprovedBy.LABEL) -> str:
    return merge_risk.approval_marker(sha, by)


BRANDONS = [labelled()]


@pytest.mark.parametrize(
    ("labels", "comments", "events", "expected"),
    [
        (set(), [bot_comment(marker())], BRANDONS, Approval.NONE),
        ({"approved"}, [bot_comment(marker())], BRANDONS, Approval.APPROVED),
        (
            {"approved"},
            [bot_comment(marker(OTHER)), bot_comment(marker(by=ApprovedBy.FIXER))],
            BRANDONS,
            Approval.APPROVED,
        ),
        ({"approved"}, [], BRANDONS, Approval.REVOKED),
        ({"approved"}, [bot_comment(marker(OTHER))], BRANDONS, Approval.REVOKED),
        ({"approved"}, [bot_comment(marker(), user=OWNER)], BRANDONS, Approval.REVOKED),
        ({"approved"}, [bot_comment(marker(), edited=True)], BRANDONS, Approval.REVOKED),
        ({"approved"}, [bot_comment("Quoting it:\n" + marker())], BRANDONS, Approval.REVOKED),
        ({"approved"}, [bot_comment(marker(SHA[:12]))], BRANDONS, Approval.REVOKED),
        ({"approved"}, [bot_comment(marker())], [], Approval.REVOKED),
        (
            {"approved"},
            [bot_comment(marker())],
            [labelled(), labelled("claude[bot]", "2026-12-01T12:00:00Z")],
            Approval.REVOKED,
        ),
        (
            {"approved"},
            [bot_comment(marker())],
            [labelled(at="2026-12-01T12:00:00Z")],
            Approval.REVOKED,
        ),
        (
            {"approved"},
            [bot_comment(marker()), bot_comment(marker(), at="2026-12-01T13:00:00Z")],
            [labelled(), labelled(at="2026-12-01T12:00:00Z")],
            Approval.APPROVED,
        ),
    ],
    ids=[
        "no-label",
        "label-and-marker",
        "marker-among-others",
        "label-without-marker",
        "marker-for-an-older-head",
        "marker-written-by-a-person",
        "marker-edited-after-posting",
        "marker-not-on-the-first-line",
        "short-sha",
        "no-label-event",
        "label-added-again-by-someone-else",
        "marker-from-before-the-label-was-added-again",
        "brandon-labels-again-and-door-records-again",
    ],
)
def test_an_approval_covers_only_the_head_door_recorded_since_brandons_label(
    labels: set[str],
    comments: list[dict[str, object]],
    events: list[dict[str, object]],
    expected: object,
) -> None:
    assert merge_risk.approval(SHA, labels, comments, events, OWNER) is expected


def test_the_approved_notice_says_auto_merge_is_on_and_what_revokes_it() -> None:
    text = merge_risk.notice(Door.ONE_WAY, [REASON], set(), FILLED_BOX, approved=True, pr="319")

    assert text is not None
    assert "One-way door, approved:" in text
    assert "auto-merge is on" in text
    assert "--add-label" not in text


def test_the_unapproved_notice_names_the_pull_request_in_the_approve_command() -> None:
    text = merge_risk.notice(Door.ONE_WAY, [REASON], set(), FILLED_BOX, pr="319")

    assert text is not None
    assert "`gh pr edit 319 --add-label approved`" in text


def jsonl(rows: list[dict[str, object]]) -> str:
    return "".join(json.dumps(row) + "\n" for row in rows)


def approval_cli(
    tmp_path: Path, labels: str, comments: str, events: str = jsonl(BRANDONS)
) -> tuple[subprocess.CompletedProcess[str], Path]:
    for name, text in (("labels", labels), ("comments", comments), ("events", events)):
        (tmp_path / name).write_text(text)
    revocation = tmp_path / "revocation"
    revocation.unlink(missing_ok=True)
    done = script(
        tmp_path,
        *("approval", "--head", SHA, "--pr", "319", "--owner", OWNER),
        *("--labels-file", str(tmp_path / "labels")),
        *("--comments-file", str(tmp_path / "comments")),
        *("--events-file", str(tmp_path / "events")),
        *("--revocation-file", str(revocation)),
    )
    return done, revocation


def test_the_approval_command_prints_a_token_and_writes_a_revocation_only_when_revoked(
    tmp_path: Path,
) -> None:
    approved, revocation = approval_cli(tmp_path, "approved\n", jsonl([bot_comment(marker())]))
    assert (approved.returncode, approved.stdout) == (0, "approval=approved\n")
    assert not revocation.exists()

    none, revocation = approval_cli(tmp_path, "door:one-way\n", "")
    assert (none.returncode, none.stdout) == (0, "approval=none\n")
    assert not revocation.exists()

    revoked, revocation = approval_cli(tmp_path, "approved\n", jsonl([bot_comment(marker(OTHER))]))
    assert (revoked.returncode, revoked.stdout) == (0, "approval=revoked\n")
    text = revocation.read_text()
    assert text.startswith(
        f"Removed the `approved` label: no approval by Brandon covers the head `{SHA[:12]}`"
    )
    assert "`gh pr edit 319 --add-label approved`" in text


@pytest.mark.parametrize("comments", ["not json\n", "[1, 2]\n"])
def test_the_approval_command_fails_on_comments_it_cant_read(tmp_path: Path, comments: str) -> None:
    done, _ = approval_cli(tmp_path, "approved\n", comments)

    assert (done.returncode, done.stdout) == (2, "")


def test_the_mark_command_writes_a_marker_the_approval_check_reads_back(tmp_path: Path) -> None:
    for by in ApprovedBy:
        done = script(tmp_path, "mark", "--sha", SHA, "--by", by.value)

        assert done.returncode == 0
        assert merge_risk.approved_shas([bot_comment(done.stdout)], LABELLED) == {SHA}
    assert script(tmp_path, "mark", "--sha", SHA[:12], "--by", "label").returncode == 2


def test_door_records_an_approval_only_from_the_repository_owners_label() -> None:
    (record,) = [step for step in steps(DOOR_WORKFLOW) if "mark --sha" in step]

    assert "github.event.label.name == 'approved'" in record
    assert "github.event.sender.login == github.repository_owner" in record
    assert '[ "$live" = "$HEAD_SHA" ]' in record


def test_door_turns_auto_merge_off_before_it_revokes_so_a_failed_revoke_still_disarms() -> None:
    names = [step.partition("\n")[0] for step in steps(DOOR_WORKFLOW)]
    (disable,) = [step for step in steps(DOOR_WORKFLOW) if "--disable-auto" in step]
    (revoke,) = [step for step in steps(DOOR_WORKFLOW) if "labels/approved" in step]

    assert "steps.approval.outputs.approval != 'approved'" in disable
    assert "-X DELETE" in revoke
    assert "if: steps.approval.outputs.approval == 'revoked'" in revoke
    assert names.index(disable.partition("\n")[0]) < names.index(revoke.partition("\n")[0])


def test_the_conflict_fixer_records_a_carried_approval_before_it_pushes() -> None:
    fixer = (WORKFLOWS / "fix-conflicts.yml").read_text(encoding="utf-8")
    (push,) = [step for step in steps(fixer) if "push -q origin" in step]

    assert push.index('mark --sha "$RESULT" --by fixer') < push.index("push -q origin")
    assert 'if [ "$APPROVAL" != carries ]; then' in push
