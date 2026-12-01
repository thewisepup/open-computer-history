#!/usr/bin/env python3
"""PreToolUse guard: blocks calls that name the live data folder or run the stable CLI from PATH.

Read, Grep and Glob are not guarded, and the stable CLI may run its read-only commands
(READ_ONLY_COMMANDS): reading live data is allowed, writing and running anything else are not.
"""

import json
import os
import re
import sys

LIVE_FOLDER_PATH = "~/Library/Application Support/ComputerHistory"
LIVE_FOLDER = re.compile(
    re.escape(LIVE_FOLDER_PATH[len("~/") :]) + r"(?=$|[/\s*;&|)<>,])", re.IGNORECASE
)
PATH_FIELDS = ("file_path", "notebook_path")
CLI = "computer-history"
DEV_CLI = ".venv/bin/" + CLI
STABLE_LINK = ".local/bin/" + CLI
READ_ONLY_COMMANDS = ("status", "logs")
GLOBAL_OPTIONS_WITH_VALUE = ("--db-path", "--log-level")
LIVE_FOLDER_MESSAGE = (
    "Blocked by .claude/hooks/guard-live-data.py: this call names Brandon's live data folder "
    f"({LIVE_FOLDER_PATH}/), which holds his real database, spool and screenshots. Use the "
    f"dev folder ({LIVE_FOLDER_PATH}-dev/) or a temp folder with --db-path and --spool-path "
    "instead. If Brandon asked for this call on live data, tell him it is blocked and let him "
    "run it himself."
)
BARE_CLI_MESSAGE = (
    f"Blocked by .claude/hooks/guard-live-data.py: a bare `{CLI}` resolves through PATH to "
    f"~/{STABLE_LINK}, the stable install, which runs on Brandon's live data folder. Only its "
    f"read-only commands may run from PATH ({', '.join(READ_ONLY_COMMANDS)}). Run the "
    f"checkout's dev CLI instead: {DEV_CLI} (in a fresh worktree, run scripts/venv-python "
    "once to create .venv). If Brandon asked for this call on the stable install, tell him it "
    "is blocked and let him run it himself."
)
UNCHECKED_MESSAGE = (
    "Blocked by .claude/hooks/guard-live-data.py: it could not check this call ({error}). "
    "Tell Brandon the guard needs fixing."
)


def names_live_folder(text):
    """Says whether text names the live data folder, ignoring quotes and repeated slashes."""
    flattened = re.sub(r"/+", "/", re.sub(r"[\"']|\\(?=\s)", "", text))
    return bool(LIVE_FOLDER.search(flattened))


def subcommand(args):
    """Returns the subcommand the CLI's arguments name, skipping global options, or None."""
    i = 0
    while i < len(args):
        arg = args[i]
        if arg == "--":
            return args[i + 1] if i + 1 < len(args) else None
        if not arg.startswith("-"):
            return arg
        takes_value = "=" not in arg and len(arg) > 2
        takes_value = takes_value and any(o.startswith(arg) for o in GLOBAL_OPTIONS_WITH_VALUE)
        i += 2 if takes_value else 1
    return None


def runs_cli_from_path(command):
    """Says whether a Bash command runs the CLI by its bare name or through the stable link,
    for anything but a read-only command."""
    from shell_commands import command_calls

    return any(
        (word == CLI or word.endswith("/" + STABLE_LINK))
        and subcommand(args) not in READ_ONLY_COMMANDS
        for word, args in command_calls(command)
    )


def blocked_reason(tool_name, tool_input, cwd):
    """Returns the message to block a tool call with, or None to let it run."""
    if tool_name == "Bash":
        command = tool_input.get("command")
        if not isinstance(command, str):
            return None
        if names_live_folder(command):
            return LIVE_FOLDER_MESSAGE
        return BARE_CLI_MESSAGE if runs_cli_from_path(command) else None
    for field in PATH_FIELDS:
        path = tool_input.get(field)
        if not isinstance(path, str) or not path:
            continue
        expanded = os.path.join(cwd or os.getcwd(), os.path.expanduser(os.path.expandvars(path)))
        for candidate in (path, expanded, os.path.realpath(expanded)):
            if names_live_folder(candidate):
                return LIVE_FOLDER_MESSAGE
    return None


def main():
    try:
        event = json.load(sys.stdin)
        reason = blocked_reason(
            event.get("tool_name", ""), event.get("tool_input") or {}, event.get("cwd")
        )
    except Exception as error:
        reason = UNCHECKED_MESSAGE.format(error=f"{type(error).__name__}: {error}")
    if reason is None:
        return
    print(reason, file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
