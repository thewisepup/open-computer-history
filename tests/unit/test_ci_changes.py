from __future__ import annotations

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "ci-changes"
NOT_REPO_DOCS = {"README.md", "posts/sqlite-wal.md"}


def reaches(*paths: str) -> dict[str, bool]:
    out = subprocess.run(
        [sys.executable, str(SCRIPT)],
        input="\n".join(paths),
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return {job: run == "true" for job, run in (line.split("=") for line in out.split())}


@pytest.mark.parametrize(
    ("paths", "python", "data", "e2e", "agent"),
    [
        (("GLOSSARY.md", "docs/milestones.md", ".claude/x/SKILL.md"), False, False, False, False),
        (("docs/DESIGN.md",), True, True, False, False),
        (
            ("tests/unit/test_install.py", "computer_history/cli/install.py"),
            True,
            False,
            False,
            False,
        ),
        (("computer_history/stable/install.py",), True, False, True, False),
        (("computer_history/stable/layout.py",), True, True, True, False),
        (("computer_history/host/live.py",), True, False, True, False),
        (("computer_history/model_eval/run.py",), True, False, True, False),
        (("computer_history/classify/run.py",), True, True, True, False),
        (("computer_history/cli/update.py", "README.md"), True, False, False, False),
        (("scripts/preflight", "tests/unit/test_preflight.py"), True, False, False, False),
        (("computer_history/cli/status.py",), True, True, True, False),
        (("computer_history/sources/capture_spool/adapter.py",), True, True, True, False),
        (("tests/data/test_synthetic_spool.py",), True, True, True, False),
        ((".claude/skills/verify-computer-history/scripts/chv",), True, True, False, False),
        (("capture-agent/Sources/CaptureAgent/SpoolWriter.swift",), True, False, True, True),
        (("fixtures/spool/records.jsonl",), True, True, True, True),
        ((".github/workflows/ci.yml",), True, True, True, True),
        (("scripts/check-changed", "tests/unit/test_check_changed.py"), True, False, False, False),
        (
            (
                "scripts/merge-risk",
                "docs/agents/merge-risk-paths.txt",
                ".github/workflows/door.yml",
                "tests/unit/test_merge_risk.py",
                "scripts/merge-resolution",
                ".github/workflows/digest.yml",
                "scripts/waiting-on-you",
                "tests/unit/test_waiting_on_you.py",
                "tests/unit/test_merge_resolution.py",
            ),
            True,
            False,
            False,
            False,
        ),
        (
            (
                "scripts/check-pr-body",
                "scripts/script_import.py",
                "formal/handoff-paths.txt",
                ".github/workflows/pr-body.yml",
                "tests/unit/test_check_pr_body.py",
            ),
            True,
            False,
            False,
            False,
        ),
        (("scripts/pr-files",), True, True, True, True),
        (("pyproject.toml",), True, True, True, False),
        (("somewhere/new.py",), True, True, True, False),
        ((), True, True, True, True),
    ],
)
def test_jobs_run_unless_every_path_is_known_not_to_reach_them(
    paths: tuple[str, ...], python: bool, data: bool, e2e: bool, agent: bool
) -> None:
    assert reaches(*paths) == {"python": python, "data": data, "e2e": e2e, "agent": agent}


def test_every_markdown_file_the_code_names_runs_the_python_checks() -> None:
    named = {
        node.value
        for path in [*(REPO / "computer_history").rglob("*.py"), *(REPO / "tests").rglob("*.py")]
        if path != Path(__file__).resolve()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and re.fullmatch(r"[\w./-]+\.md", node.value)
    }
    tracked = subprocess.run(
        ["git", "ls-files", "*.md"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout.split()

    unchecked = [
        doc
        for name in named - NOT_REPO_DOCS
        for doc in tracked
        if doc.endswith(name) and not reaches(doc)["python"]
    ]

    assert unchecked == [], f"add these to READ_BY_TESTS in scripts/ci-changes: {unchecked}"
