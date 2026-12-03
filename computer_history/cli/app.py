from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TextIO

import computer_history
from computer_history.cli import formatting
from computer_history.cli.agent_guard import cmd_check_agent_install, cmd_install_agent
from computer_history.cli.backfill import cmd_backfill
from computer_history.cli.backup import backup_arg, cmd_backup, cmd_restore
from computer_history.cli.classifier import add_classifier_commands, cmd_classifier
from computer_history.cli.classify import classify_arguments, cmd_classify
from computer_history.cli.classify_backfill import (
    classify_backfill_arguments,
    cmd_classify_backfill,
)
from computer_history.cli.db import (
    DB_PATH_HELP,
    StoreUnavailable,
    db_path_after_command,
    store_unavailable,
)
from computer_history.cli.dev import add_dev_commands, cmd_dev
from computer_history.cli.ingest import cmd_ingest
from computer_history.cli.install import cmd_install, cmd_uninstall
from computer_history.cli.logs import cmd_logs
from computer_history.cli.profile import profile_line
from computer_history.cli.rebuild import cmd_rebuild_signals
from computer_history.cli.status import cmd_status
from computer_history.cli.timeline import cmd_timeline, timeline_arguments
from computer_history.cli.update import cmd_rollback, cmd_update
from computer_history.cli.watchdog import cmd_watchdog
from computer_history.cli.work_types import add_work_types_commands, cmd_work_types
from computer_history.failures import CommandFailed
from computer_history.host import Host, LiveHost
from computer_history.logs import LEVEL_NAMES, configure, resolve_level, resolve_log_dir
from computer_history.sources import POLL_INTERVAL_SECONDS
from computer_history.sources.activitywatch import DEFAULT_AW_URL
from computer_history.sources.capture_spool import RECORD_KINDS, SPOOL_ENV_VAR, SPOOL_VERSION
from computer_history.stable import (
    FIRST_CYCLE_WAIT_SECONDS,
    InstallBusy,
    holding_install_lock,
    stable_layout,
)
from computer_history.store import (
    LiveDatabaseRefused,
    Profile,
    live_folder,
    resolve_db_path,
    resolve_dev_db_path,
    running_code,
)

CODE_LOCATION = Path(computer_history.__file__).resolve().parent

log = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="computer-history",
        description="Local activity store and ActivityWatch ingest.",
    )
    parser.add_argument("--db-path", help=DB_PATH_HELP)
    parser.add_argument(
        "--spool-reads",
        action=PrintSpoolReads,
        nargs=0,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--log-level",
        type=str.upper,
        choices=LEVEL_NAMES,
        help="lowest level logged, to stderr and the log file (default:"
        " $COMPUTER_HISTORY_LOG_LEVEL, else INFO to the file and, except for ingest --watch,"
        " WARNING to stderr)",
    )
    db_after_command = db_path_after_command()
    aw = argparse.ArgumentParser(add_help=False)
    aw.add_argument(
        "--aw-url",
        default=DEFAULT_AW_URL,
        help=f"ActivityWatch API base URL (default: {DEFAULT_AW_URL})",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    for command in COMMANDS.values():
        parents = [db_after_command] if command.needs_db else []
        parents += [aw] if command.reads_aw else []
        sub = subparsers.add_parser(
            command.name, help=command.help, description=command.help, parents=parents
        )
        command.add_arguments(sub)
    return parser


def spool_reads_answer() -> str:
    """The --spool-reads JSON line, whose keys older stable versions parse."""
    return json.dumps(
        {"spool_version": SPOOL_VERSION, "kinds": [kind.value for kind in RECORD_KINDS]}
    )


class PrintSpoolReads(argparse.Action):
    """Print the spool version and record kinds this code reads, and exit."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        print(spool_reads_answer())
        parser.exit()


def add_logs_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--since",
        type=since_arg,
        help="only records from this long ago (30m, 2h, 1d) or this ISO date/datetime on",
    )
    sub.add_argument(
        "--level",
        type=str.lower,
        choices=[name.lower() for name in LEVEL_NAMES],
        default="debug",
        help="only records at this level or above (default: every record)",
    )
    sub.add_argument("--run", help="only records of this run id")
    sub.add_argument(
        "--logger",
        help="only records from this logger or below it (ingest, sources.activitywatch, ...)",
    )
    sub.add_argument("--json", action="store_true", help="print the raw JSON lines")


def _no_arguments(sub: argparse.ArgumentParser) -> None:
    pass


def _spool_path_argument(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--spool-path",
        help=f"capture spool folder (default: ${SPOOL_ENV_VAR}, else spool/ beside the database)",
    )


def _status_arguments(sub: argparse.ArgumentParser) -> None:
    _spool_path_argument(sub)
    sub.add_argument(
        "--json", action="store_true", help="print the report as one JSON object (UTC ISO times)"
    )


def _classify_arguments(sub: argparse.ArgumentParser) -> None:
    _spool_path_argument(sub)
    classify_arguments(sub)


def _classify_backfill_arguments(sub: argparse.ArgumentParser) -> None:
    _spool_path_argument(sub)
    classify_backfill_arguments(sub)


def _ingest_arguments(sub: argparse.ArgumentParser) -> None:
    _spool_path_argument(sub)
    sub.add_argument(
        "--watch",
        action="store_true",
        help=f"poll every {POLL_INTERVAL_SECONDS}s until interrupted (Ctrl-C)",
    )


def _rebuild_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--allow-shrink",
        action="store_true",
        help="allow a rebuild that drops more than half of the existing signals"
        " (refused by default as a likely mapping bug)",
    )


def _backfill_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--start",
        type=when_arg,
        help="backfill from this ISO date/datetime (local time unless it has an"
        " offset) instead of where the ActivityWatch buckets begin",
    )
    sub.add_argument(
        "--end",
        type=when_arg,
        help="stop at this ISO date/datetime (default: the time the source's ingest"
        " is settled until, or now; never later than those)",
    )
    sub.add_argument(
        "--dry-run",
        action="store_true",
        help="discover sources and print the planned chunks; write nothing",
    )


def _restore_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "backup",
        type=backup_arg,
        help="the day of a daily backup (YYYY-MM-DD), or the path of a backup or a"
        " set-aside database",
    )


def _update_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--wait",
        type=float,
        default=FIRST_CYCLE_WAIT_SECONDS,
        metavar="SECONDS",
        help="how long to wait for the backend's first ingest cycle on the new version"
        f" before falling back (default: {FIRST_CYCLE_WAIT_SECONDS:g}; a long migration"
        " needs more)",
    )


def _check_agent_install_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--force",
        action="store_true",
        help="allow the install even when conditions are unmet, listing each one skipped",
    )


def _install_agent_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument("app", type=Path, help="the built ComputerHistoryAgent.app")


SINCE_UNITS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def since_arg(value: str) -> datetime:
    amount, unit = value[:-1], value[-1:].lower()
    if unit in SINCE_UNITS and amount.isdigit():
        return formatting.utc_now() - timedelta(seconds=int(amount) * SINCE_UNITS[unit])
    return when_arg(value)


def when_arg(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"not an ISO date or datetime: {value!r} (e.g. 2026-11-01 or 2026-11-01T09:00)"
        ) from exc
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.astimezone(UTC)


@dataclass(frozen=True)
class Command:
    """One command: its help, its handler and own arguments, whether it takes --db-path and
    --aw-url, and whether it reads or changes the stable install."""

    name: str
    help: str
    run: Callable[[argparse.Namespace], int]
    add_arguments: Callable[[argparse.ArgumentParser], None] = _no_arguments
    needs_db: bool = False
    reads_aw: bool = False
    reads_install: bool = False
    locks_install: bool = False


COMMANDS: dict[str, Command] = {
    command.name: command
    for command in (
        Command(
            "ingest",
            "Ingest settled ActivityWatch events and the capture spool into the store.",
            cmd_ingest,
            _ingest_arguments,
            needs_db=True,
            reads_aw=True,
        ),
        Command(
            "status",
            "Show store and source status.",
            cmd_status,
            _status_arguments,
            needs_db=True,
            reads_aw=True,
        ),
        Command(
            "rebuild-signals",
            "Rebuild derived signals from stored observations (blocks ingest while running).",
            cmd_rebuild_signals,
            _rebuild_arguments,
            needs_db=True,
        ),
        Command(
            "backfill",
            "One-time ingest of existing ActivityWatch history, in bounded chunks"
            " (idempotent: re-running adds nothing).",
            cmd_backfill,
            _backfill_arguments,
            needs_db=True,
            reads_aw=True,
        ),
        Command(
            "backup",
            "Take today's backup of the database into the backups folder beside it, checked for"
            " integrity, keeping the newest seven days (run daily by the stable install).",
            cmd_backup,
            needs_db=True,
        ),
        Command(
            "restore",
            "Put a backup in the database's place: the stable install stops its backend first"
            " and starts it again after. The current database is set aside, never deleted.",
            cmd_restore,
            _restore_arguments,
            needs_db=True,
        ),
        Command(
            "update",
            "Move the stable install to the newest main commit that passed the release gate:"
            " back up the database, restart the backend on it, and fall back on its own if its"
            " first ingest cycle does not complete; then swap in a changed capture agent and put"
            " the old one back if it records nothing while you are active.",
            cmd_update,
            _update_arguments,
            reads_aw=True,
            reads_install=True,
            locks_install=True,
        ),
        Command(
            "rollback",
            "Switch the stable install back to its previous version (no network needed).",
            cmd_rollback,
            reads_install=True,
            locks_install=True,
        ),
        Command(
            "install",
            "Set up the stable install from the newest main commit that passed the release"
            " gate, and start the backend at login from it (safe to re-run).",
            cmd_install,
            reads_install=True,
            locks_install=True,
        ),
        Command(
            "uninstall",
            "Remove the stable install, its LaunchAgents and PATH link; keep the data.",
            cmd_uninstall,
            reads_install=True,
            locks_install=True,
        ),
        Command(
            "check-agent-install",
            "Refuse to install the capture agent from this checkout by hand unless it is on"
            " main, clean, at origin/main, its capture-agent checks passed in CI, and the stable"
            " backend is at that commit or newer (run by the agent's install script; changes"
            " nothing).",
            cmd_check_agent_install,
            _check_agent_install_arguments,
            reads_install=True,
        ),
        Command(
            "install-agent",
            "Put a built capture agent app at its fixed path, register it and wait until it"
            " runs, registering it again if it does not start (run by the agent's install"
            " script).",
            cmd_install_agent,
            _install_agent_arguments,
            reads_install=True,
            locks_install=True,
        ),
        Command(
            "watchdog",
            "Check once that the capture agent, ActivityWatch and the backend are recording, post"
            " a notification for a problem or a cleared one, and reopen ActivityWatch if it is"
            " down (run every minute by its LaunchAgent).",
            cmd_watchdog,
            _spool_path_argument,
            needs_db=True,
            reads_aw=True,
        ),
        Command(
            "dev",
            "Developer tools: build-db makes a database of synthetic history, record-replies"
            " records a real model's labels for one, snapshot copies the live database into the"
            " dev folder, eval scores models on labelled windows.",
            cmd_dev,
            add_dev_commands,
        ),
        Command(
            "classify",
            "Classification: --once labels every settled window not yet decided and rebuilds the"
            " blocks around them, inspect shows why a window got its outcome, runs lists recent"
            " runs.",
            cmd_classify,
            _classify_arguments,
            needs_db=True,
        ),
        Command(
            "classify-backfill",
            "Label a range older than the classification horizon: prints its windows still to do"
            " and what they cost at most, and asks first; --retry-failed clears failed windows"
            " so the next run tries them again.",
            cmd_classify_backfill,
            _classify_backfill_arguments,
            needs_db=True,
        ),
        Command(
            "timeline",
            "Show a day's blocks (project or Unassigned, work type, time range, summary) and its"
            " AFK and unobserved stretches.",
            cmd_timeline,
            timeline_arguments,
            needs_db=True,
        ),
        Command(
            "work-types",
            "The work types the classifier chooses from: add adds one or several, list shows them,"
            " suggest offers candidates from recent activity.",
            cmd_work_types,
            add_work_types_commands,
            needs_db=True,
        ),
        Command(
            "classifier",
            "Classifier settings: set-key stores the OpenRouter API key in this profile's"
            " Keychain entry.",
            cmd_classifier,
            add_classifier_commands,
        ),
        Command(
            "logs",
            "Show the JSON log's records, filtered by time, level, run or logger.",
            cmd_logs,
            add_logs_arguments,
        ),
    )
}


def main(
    argv: Sequence[str] | None = None, *, code: Path = CODE_LOCATION, host: Host | None = None
) -> int:
    """Run one command; the profile is decided from where the code runs."""
    args = build_parser().parse_args(argv)
    try:
        level = resolve_level(args.log_level)
    except ValueError as exc:
        print(f"computer-history: {exc}", file=sys.stderr)
        return 2
    running = running_code(code)
    args.profile = running.profile
    args.log_dir = resolve_log_dir(dev=running.profile is Profile.DEV)
    watching = getattr(args, "watch", False)
    configure(
        f"{args.command} --watch" if watching else args.command,
        level=level,
        long_running=watching,
        log_dir=args.log_dir,
    )
    args.host = LiveHost() if host is None else host
    args.code = code
    command = COMMANDS[args.command]
    uses = None
    try:
        args.database = _database(args, command)
    except LiveDatabaseRefused as exc:
        print(
            profile_line(running, code, "database refused"), file=_profile_stream(args), flush=True
        )
        return _refused(exc)
    if args.database is not None:
        uses = f"database {args.database}"
    elif command.reads_install:
        uses = f"stable install {live_folder()}"
    elif args.command == "dev" and args.dev_command == "build-db":
        uses = f"output {args.out}"
    print(profile_line(running, code, uses), file=_profile_stream(args), flush=True)
    try:
        if not _changes_the_install(args, command):
            return command.run(args)
        with holding_install_lock(stable_layout()):
            return command.run(args)
    except InstallBusy as exc:
        print(f"{args.command} refused: {exc}", file=sys.stderr)
        return 1
    except LiveDatabaseRefused as exc:
        return _refused(exc)
    except StoreUnavailable as exc:
        return store_unavailable(exc.store)
    except CommandFailed as exc:
        print(f"{_command_name(args)} failed: {exc.message}", file=sys.stderr)
        return exc.exit_code
    except Exception:
        log.critical("command crashed", exc_info=True)
        return 1


def _command_name(args: argparse.Namespace) -> str:
    subcommand = getattr(args, f"{args.command.replace('-', '_')}_command", None)
    return args.command if subcommand is None else f"{args.command} {subcommand}"


def _changes_the_install(args: argparse.Namespace, command: Command) -> bool:
    if args.command == "restore":
        return args.profile is Profile.STABLE
    return command.locks_install


def _database(args: argparse.Namespace, command: Command) -> Path | None:
    if command.needs_db:
        return resolve_db_path(args.db_path, args.profile)
    if args.command == "dev" and args.dev_command == "snapshot":
        return resolve_dev_db_path(args.db_path)
    if args.command == "dev" and args.dev_command == "eval" and args.eval_command == "draw":
        return resolve_dev_db_path(args.db_path)
    return None


def _profile_stream(args: argparse.Namespace) -> TextIO:
    """stderr for logs, whose stdout is its records, and for status --json and timeline --json,
    whose stdout is one JSON object."""
    if args.command == "logs" or (args.command in ("status", "timeline") and args.json):
        return sys.stderr
    return sys.stdout


def _refused(exc: LiveDatabaseRefused) -> int:
    print(f"refused: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
