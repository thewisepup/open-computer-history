#!/usr/bin/env python3
"""PreToolUse guard: blocks Bash calls that run the TLC model check (formal/check.sh or TLC itself)."""

import json
import os
import sys

SCRIPT = "formal/check.sh"
SHELLS = {"sh", "bash", "zsh", "dash", "source", "."}
TLC_CLASS = "tlc2.TLC"
MESSAGE = (
    "Blocked by .claude/hooks/guard-formal-check.py: the TLC model check (formal/check.sh) runs "
    "only by hand. Ask Brandon to run it himself, e.g. `formal/check.sh` or "
    "`formal/check.sh --all`; a diff "
    "touching formal/handoff-paths.txt gets a [Gap] call-out in its PR instead."
)
UNCHECKED_MESSAGE = (
    "Blocked by .claude/hooks/guard-formal-check.py: it could not check this call ({error}). "
    "Tell Brandon the guard needs fixing."
)


def is_formal(path):
    path = os.path.normpath(path)
    return path == "formal" or path.endswith("/formal")


def shell_script(args, options_with_value):
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in options_with_value:
            skip = True
        elif not arg.startswith(("-", "+")):
            return arg
    return ""


def runs_check(word, args, in_formal, options_with_value):
    target = word
    if os.path.basename(word) in SHELLS:
        target = shell_script(args, options_with_value)
    path = os.path.normpath(target) if target else ""
    if path == SCRIPT or path.endswith("/" + SCRIPT):
        return True
    if in_formal and os.path.basename(path) == "check.sh":
        return True
    if os.path.basename(word) == "tlc":
        return True
    return os.path.basename(word) == "java" and any(TLC_CLASS in arg for arg in args)


def blocked_reason(tool_name, tool_input):
    if tool_name != "Bash":
        return None
    command = tool_input.get("command")
    if not isinstance(command, str):
        return None
    from shell_commands import SHELL_OPTIONS_WITH_VALUE, command_calls

    in_formal = False
    for word, args in command_calls(command):
        if os.path.basename(word) in ("cd", "pushd"):
            in_formal = bool(args) and is_formal(args[-1])
        elif runs_check(word, args, in_formal, SHELL_OPTIONS_WITH_VALUE):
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
