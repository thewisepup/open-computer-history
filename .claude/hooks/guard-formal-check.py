#!/usr/bin/env python3
"""PreToolUse guard: blocks Bash calls that run the TLC model check (formal/check.sh or TLC itself).

The check runs for minutes on every core, and only Brandon starts it (AGENTS.md, `formal/`).
"""

import json
import os
import sys

SCRIPT = "formal/check.sh"
SHELLS = {"sh", "bash", "zsh", "dash", "source", "."}
TLC_CLASS = "tlc2.TLC"
MESSAGE = (
    "Blocked by .claude/hooks/guard-formal-check.py: the TLC model check (formal/check.sh) runs "
    "only by hand. Ask Brandon to run it himself, e.g. `formal/check.sh` or "
    "`formal/check.sh --all` (.claude/skills/verify-spool-handoff/SKILL.md, \"Run\"); a diff "
    "touching formal/handoff-paths.txt gets a [Gap] call-out in its PR instead."
)
UNCHECKED_MESSAGE = (
    "Blocked by .claude/hooks/guard-formal-check.py: it could not check this call ({error}). "
    "Tell Brandon the guard needs fixing."
)


def is_formal(path):
    path = os.path.normpath(path)
    return path == "formal" or path.endswith("/formal")


def runs_check(word, args, in_formal):
    target = word
    if os.path.basename(word) in SHELLS:
        target = next((arg for arg in args if not arg.startswith("-")), "")
    path = os.path.normpath(target) if target else ""
    if path == SCRIPT or path.endswith("/" + SCRIPT):
        return True
    if in_formal and os.path.basename(path) == "check.sh":
        return True
    return os.path.basename(word) == "tlc" or any(TLC_CLASS in arg for arg in args)


def blocked_reason(tool_name, tool_input):
    if tool_name != "Bash":
        return None
    command = tool_input.get("command")
    if not isinstance(command, str):
        return None
    from shell_commands import command_calls

    in_formal = False
    for word, args in command_calls(command):
        if os.path.basename(word) == "cd":
            in_formal = bool(args) and is_formal(args[-1])
        elif runs_check(word, args, in_formal):
            return MESSAGE
    return None


def main():
    try:
        event = json.load(sys.stdin)
        reason = blocked_reason(event.get("tool_name", ""), event.get("tool_input") or {})
    except Exception as error:
        reason = UNCHECKED_MESSAGE.format(error=f"{type(error).__name__}: {error}")
    if reason is None:
        return
    print(reason, file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
