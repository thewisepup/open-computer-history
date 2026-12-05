"""The PreToolUse hook that keeps agents from running the TLC model check."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]
HOOK = "guard-formal-check.py"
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


def run_hook(stdin: str) -> tuple[int, str]:
    done = subprocess.run(
        hook_command(),
        shell=True,
        input=stdin,
        capture_output=True,
        text=True,
        env={**os.environ, "CLAUDE_PROJECT_DIR": str(REPO)},
        cwd=REPO,
        timeout=10,
    )
    return done.returncode, done.stderr


def run_tool(tool_input: dict[str, Any], tool_name: str = "Bash") -> tuple[int, str]:
    event = {"hook_event_name": "PreToolUse", "tool_name": tool_name, "tool_input": tool_input}
    return run_hook(json.dumps(event))


@pytest.mark.parametrize(
    "command",
    [
        "formal/check.sh",
        "formal/check.sh --all",
        "./formal/check.sh one_ingest",
        '"$CLAUDE_PROJECT_DIR/formal/check.sh"',
        "/Users/x/repo/formal/check.sh",
        "bash formal/check.sh",
        "sh -x formal/check.sh --all",
        "cd formal && ./check.sh",
        "cd /Users/x/repo/formal; sh check.sh",
        "bash -c 'formal/check.sh'",
        "git pull && formal/check.sh 2>&1 | tail",
        "java -cp tla2tools.jar tlc2.TLC SpoolHandoff.tla",
        "bash -o pipefail formal/check.sh",
        "pushd formal && ./check.sh",
    ],
)
def test_running_the_model_check_is_blocked(command: str) -> None:
    code, reason = run_tool({"command": command})

    assert code == BLOCKED
    assert "Ask Brandon to run it himself" in reason


@pytest.mark.parametrize(
    "command",
    [
        "cat formal/check.sh",
        "git diff formal/check.sh",
        "grep -n tlc formal/check.sh",
        "cd formal && cd .. && ./check.sh",
        "capture-agent/scripts/test.sh",
        "echo 'formal/check.sh' > notes.md",
        "grep -rn tlc2.TLC formal",
        "git log -S tlc2.TLC",
        "",
    ],
)
def test_reading_the_script_and_other_commands_pass(command: str) -> None:
    assert run_tool({"command": command}) == (0, "")


def test_other_tools_pass() -> None:
    assert run_tool({"file_path": "formal/check.sh", "content": "x"}, "Write") == (0, "")


def test_a_call_it_cant_check_is_blocked_with_a_reason() -> None:
    code, reason = run_hook("not json")

    assert code == BLOCKED
    assert "could not check this call" in reason
