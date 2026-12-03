"""The PreToolUse hook that keeps agents from adding the `approved` label."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
HOOK = "guard-approved-label.py"
BLOCKED = 2


def hook_command() -> str:
    settings = json.loads((REPO / ".claude" / "settings.json").read_text())
    (command,) = [
        hook["command"]
        for entry in settings["hooks"]["PreToolUse"]
        if entry["matcher"] == "Bash"
        for hook in entry["hooks"]
        if HOOK in hook["command"]
    ]
    return command


def run_hook(tool_input: dict[str, Any], tool_name: str = "Bash") -> tuple[int, str]:
    event = {"hook_event_name": "PreToolUse", "tool_name": tool_name, "tool_input": tool_input}
    done = subprocess.run(
        hook_command(),
        shell=True,
        input=json.dumps(event),
        capture_output=True,
        text=True,
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(REPO)},
        cwd=REPO,
        timeout=10,
    )
    return done.returncode, done.stderr


@pytest.mark.parametrize(
    "command",
    [
        "gh pr edit 319 --add-label approved",
        "gh pr edit 319 --add-label=approved",
        'gh pr edit 319 --add-label "door:one-way, Approved"',
        "gh issue edit 319 --add-label approved",
        "gh pr create --title t --body b --label approved",
        "gh pr create -l approved",
        "gh pr create -lapproved",
        "cd /tmp && gh pr edit 3 --add-label approved",
        "bash -c 'gh pr edit 3 --add-label approved'",
        "gh api repos/o/r/issues/3/labels -f 'labels[]=approved'",
        "gh api -X PATCH repos/o/r/issues/3 -f labels[]=approved",
        "gh api --method=post repos/o/r/issues/3 -f 'labels[]=approved'",
        "gh api --method POST repos/o/r/issues/3/labels --input - <<'EOF'\n"
        '{"labels": ["approved"]}\nEOF',
        "gh api graphql -f query='mutation { addLabelsToLabelable(input: {}) { x } }'",
        'gh pr comment 3 --body "<!-- approved-sha: abc -->"',
        "gh api repos/o/r/issues/3/comments -f body='<!-- approved-sha: abc -->'",
    ],
)
def test_adding_the_approved_label_or_writing_its_marker_is_blocked(command: str) -> None:
    code, reason = run_hook({"command": command})

    assert code == BLOCKED
    assert "only Brandon adds it" in reason
    assert "gh pr edit <number> --add-label approved" in reason


@pytest.mark.parametrize(
    "command",
    [
        "gh pr edit 319 --add-label door:one-way",
        "gh pr edit 319 --remove-label approved",
        "gh pr edit 319 --add-label approved-later",
        "gh pr list --label approved",
        "gh pr view 319 --json labels",
        "gh api repos/o/r/issues/3/labels --jq '.[].name' | grep -x approved",
        "gh api repos/o/r/issues/3/labels -f 'labels[]=door:one-way'",
        "grep -rn approved-sha scripts",
        "gh api repos/o/r/issues/3/comments --jq '.[].body | contains(\"approved-sha\")'",
        "gh api -X GET repos/o/r/issues/3/labels -f per_page=100 && echo approved",
        "gh api -X POST repos/o/r/issues/3/comments -f body=hi && echo approved label",
        "echo 'gh pr edit 3 --add-label approved' > notes.md",
        "",
    ],
)
def test_other_label_changes_and_reads_pass(command: str) -> None:
    assert run_hook({"command": command}) == (0, "")


def test_other_tools_pass() -> None:
    assert run_hook({"file_path": "x.md", "content": "--add-label approved"}, "Write") == (0, "")


def test_a_call_it_cant_check_is_blocked_with_a_reason() -> None:
    done = subprocess.run(
        hook_command(),
        shell=True,
        input="not json",
        capture_output=True,
        text=True,
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(REPO)},
        cwd=REPO,
        timeout=10,
    )

    assert done.returncode == BLOCKED
    assert "could not check this call" in done.stderr
