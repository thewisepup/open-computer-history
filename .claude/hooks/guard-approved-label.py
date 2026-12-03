#!/usr/bin/env python3
"""PreToolUse guard: blocks Bash calls that add the `approved` label or write an approval marker.

Only Brandon approves a one-way pull request (docs/agents/merge-risk.md), and agents run gh with
his login. Taking the label off stays allowed.
"""

import json
import os
import re
import sys

LABEL = "approved"
APPROVED = re.compile(r"\bapproved\b", re.IGNORECASE)
LABELS = re.compile(r"label", re.IGNORECASE)
MARKER = "approved-sha"
LABEL_FLAGS = {"edit": ("--add-label",), "create": ("--label", "-l")}
FIELD_FLAGS = ("-f", "-F", "--field", "--raw-field", "--input")
METHOD_FLAGS = ("-X", "--method")
COMMENTS = ("comment", "edit", "create")
MESSAGE = (
    "Blocked by .claude/hooks/guard-approved-label.py: the `approved` label approves a one-way "
    "pull request so it merges itself on green CI, and only Brandon adds it "
    '(docs/agents/merge-risk.md, "Approving a one-way pull request"). If he asked you to '
    "approve one, tell him to run it himself: gh pr edit <number> --add-label approved"
)
UNCHECKED_MESSAGE = (
    "Blocked by .claude/hooks/guard-approved-label.py: it could not check this call ({error}). "
    "Tell Brandon the guard needs fixing."
)


def flag_values(args, flags):
    """The values given to any of flags, as --flag value, --flag=value or -fvalue."""
    values = []
    for i, arg in enumerate(args):
        for flag in flags:
            if arg == flag and i + 1 < len(args):
                values.append(args[i + 1])
            elif arg.startswith(flag + "="):
                values.append(arg[len(flag) + 1 :])
            elif len(flag) == 2 and arg.startswith(flag) and not arg.startswith("--"):
                values.append(arg[2:])
    return values


def adds_label(args):
    """Whether gh pr|issue edit|create arguments add the approved label."""
    if len(args) < 2 or args[0] not in ("pr", "issue") or args[1] not in LABEL_FLAGS:
        return False
    values = flag_values(args[2:], LABEL_FLAGS[args[1]])
    return any(name.strip().lower() == LABEL for value in values for name in value.split(","))


def api_writes(args):
    """Whether gh api arguments send a write: a method other than GET, or fields without one."""
    methods = [m.upper() for m in flag_values(args, METHOD_FLAGS)]
    if methods:
        return methods[-1] != "GET"
    return bool(flag_values(args, FIELD_FLAGS)) or any(a in FIELD_FLAGS for a in args)


def api_writes_label(args, command):
    """Whether a gh api write names both a label and `approved`, in its arguments or, with
    --input, anywhere in the command, where a heredoc's body sits."""
    text = " ".join(args) + ("\n" + command if "--input" in args else "")
    if MARKER in text:
        return True
    return "addLabelsToLabelable" in text or bool(APPROVED.search(text) and LABELS.search(text))


def blocked_reason(tool_name, tool_input):
    if tool_name != "Bash":
        return None
    command = tool_input.get("command")
    if not isinstance(command, str):
        return None
    from shell_commands import command_calls

    for word, args in command_calls(command):
        if os.path.basename(word) != "gh":
            continue
        writes_comment = len(args) > 1 and args[0] in ("pr", "issue") and args[1] in COMMENTS
        if adds_label(args) or (writes_comment and any(MARKER in arg for arg in args)):
            return MESSAGE
        if args[:1] == ["api"] and api_writes(args[1:]) and api_writes_label(args[1:], command):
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
