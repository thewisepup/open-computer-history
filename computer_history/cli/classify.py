from __future__ import annotations

import argparse
import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from functools import partial
from pathlib import Path

from computer_history.classify import (
    BackfillRunning,
    ClassifierSettings,
    OpenRouterClient,
    RunAudit,
    RunReport,
    SourceHealth,
    StartupGate,
    WindowAudit,
    classify_counted,
    classify_streak,
    holding_run_lock,
    inspect_window,
    notify_needs_you,
    prompt_messages,
    prune_expired_calls,
    read_settings,
    recent_run_audits,
    require_api_key,
    window_key,
)
from computer_history.cli import formatting
from computer_history.cli.db import db_path_after_command, opened_store
from computer_history.logs import fields
from computer_history.sources import notify_streak, resolve_spool_path
from computer_history.sources.capture_spool import agent_config_path
from computer_history.store import (
    CLASSIFICATION_WINDOW,
    Purpose,
    RunKind,
    RunRecord,
    StoredCall,
    WindowOutcome,
    WindowRecord,
)
from computer_history.watchdog import (
    Check,
    Finding,
    Verdict,
    WatchdogFile,
    WatchdogState,
    running_since,
    stopped,
)

DEFAULT_RUNS_SHOWN = 20

log = logging.getLogger(__name__)


def classify_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--once",
        action="store_true",
        help="one run over every settled classification window not yet decided",
    )
    sub.set_defaults(classify_parser=sub)
    commands = sub.add_subparsers(dest="classify_command", metavar="{inspect,runs}")
    inspect_help = (
        "Show why a classification window has its outcome: its ledger row, the run that decided"
        " it, and each kept model call that asked about it, with its reply and errors."
    )
    inspect = commands.add_parser(
        "inspect",
        help=inspect_help,
        description=inspect_help,
        parents=[db_path_after_command()],
    )
    inspect.add_argument(
        "--window",
        type=window_arg,
        required=True,
        help="a time inside the window, as an ISO date and time (local unless it carries an"
        " offset or Z)",
    )
    inspect.add_argument("--show-prompt", action="store_true", help="print each call's full prompt")
    runs_help = "List recent classification runs with their outcome, windows, calls and cost."
    runs = commands.add_parser(
        "runs", help=runs_help, description=runs_help, parents=[db_path_after_command()]
    )
    runs.add_argument(
        "--limit",
        type=positive_int,
        default=DEFAULT_RUNS_SHOWN,
        help=f"how many runs to list (default: {DEFAULT_RUNS_SHOWN})",
    )


def window_arg(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value).astimezone()
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an ISO date and time: {value!r}") from exc


def positive_int(value: str) -> int:
    if not value.isdigit() or int(value) == 0:
        raise argparse.ArgumentTypeError(f"not a positive whole number: {value!r}")
    return int(value)


def cmd_classify(args: argparse.Namespace) -> int:
    command: str | None = args.classify_command
    if (command is None) == (not args.once):
        parser: argparse.ArgumentParser = args.classify_parser
        parser.error("give either --once or one of inspect and runs")
    return CLASSIFY_HANDLERS[command or "--once"](args)


def classifier_settings(database: Path) -> ClassifierSettings:
    """The classifier section of the config file beside the database, its problems logged."""
    settings = read_settings(agent_config_path(database))
    for problem in settings.problems:
        log.warning("classifier config problem", extra=fields(error=problem))
    return settings


def cmd_classify_once(args: argparse.Namespace) -> int:
    settings = classifier_settings(args.database)
    try:
        report = _classify_once(args, settings)
    except BackfillRunning as exc:
        log.info("classification run skipped", extra=fields(error=str(exc)))
        print(f"Skipped: {exc}; the next hourly run takes what it leaves.")
        return 0
    for line in report_lines(report):
        print(line)
    for problem in settings.problems:
        print(f"  config problem: {problem}")
    return 0


def _classify_once(
    args: argparse.Namespace, settings: ClassifierSettings
) -> RunReport | StartupGate | None:
    with (
        holding_run_lock(args.database),
        opened_store(args.database, Purpose.WRITE_EXISTING) as conn,
    ):
        now = formatting.utc_now()
        health = source_health(args, now)
        prune_expired_calls(conn, now)
        client = OpenRouterClient(require_api_key(args.host, args.profile))
        streak = classify_streak(args.database, partial(notify_streak, args.host))
        try:
            return classify_counted(
                conn,
                client,
                args.host,
                streak,
                now=now,
                health=health,
                horizon=settings.horizon,
                cap=settings.cap,
                text_budget=settings.text_budget,
            )
        finally:
            notify_needs_you(
                conn,
                args.database,
                args.profile,
                args.host,
                now=now,
                horizon=settings.horizon,
                cap=settings.cap,
            )


def source_health(args: argparse.Namespace, now: datetime) -> SourceHealth:
    """The spool and what the running watchdog last judged of the sources."""
    watchdog, _ = WatchdogFile.beside(args.database).read()
    problems = _problems(watchdog, now)
    agent = problems.get(Check.CAPTURE_AGENT)
    return SourceHealth(
        resolve_spool_path(args.spool_path, args.database, args.profile),
        agent_dead_since=None if agent is None else agent.last_seen,
        activitywatch_down=Check.ACTIVITYWATCH in problems,
        watching_since=running_since(watchdog, now),
    )


def _problems(watchdog: WatchdogState, now: datetime) -> dict[Check, Finding]:
    """The running watchdog's findings of a problem, by check."""
    if stopped(watchdog, now):
        return {}
    return {found.check: found for found in watchdog.findings if found.verdict is Verdict.PROBLEM}


def cmd_inspect(args: argparse.Namespace) -> int:
    with opened_store(args.database, Purpose.READ) as conn:
        audit = inspect_window(conn, args.window)
    for line in inspect_lines(audit, show_prompt=args.show_prompt):
        print(line)
    return 0


def cmd_runs(args: argparse.Namespace) -> int:
    with opened_store(args.database, Purpose.READ) as conn:
        audits = recent_run_audits(conn, args.limit, now=formatting.utc_now())
    for line in runs_lines(audits):
        print(line)
    return 0


CLASSIFY_HANDLERS: Mapping[str, Callable[[argparse.Namespace], int]] = {
    "--once": cmd_classify_once,
    "inspect": cmd_inspect,
    "runs": cmd_runs,
}


def report_lines(report: RunReport | StartupGate | None) -> list[str]:
    if report is None:
        return ["Nothing to classify: ActivityWatch has settled no time yet."]
    if isinstance(report, StartupGate):
        return gate_lines(report)
    span = f"{formatting.when(report.start)} to {formatting.when(report.end)}"
    if report.run_id is None:
        return [
            f"Nothing to classify: every settled window from {span} is decided.",
            *_capped_lines(report),
        ]
    windows = report.windows.total()
    lines = [
        f"Classified {windows} {formatting.plural('window', windows)} from {span}"
        f" (run {report.run_id}): {_counts(report.windows)}",
    ]
    if report.taken_again:
        again = len(report.taken_again)
        lines.append(f"  {again} {formatting.plural('window', again)} taken again for late data")
    if report.relabelled:
        relabelled = report.relabelled
        lines.append(
            f"  {relabelled} {formatting.plural('window', relabelled)} labelled again for the"
            " bootstrap re-label"
        )
    if report.relabel_paused:
        lines.append(
            "  bootstrap re-label paused: the rest of the spend cap is kept for new windows"
        )
    if report.without:
        lines.append(
            "  decided without "
            + ", ".join(f"{stream} ({count})" for stream, count in sorted(report.without.items()))
        )
    lines += [
        f"  {report.calls} model {formatting.plural('call', report.calls)},"
        f" {report.input_tokens} input and {report.output_tokens} output tokens,"
        f" ${report.cost:.4f}",
        f"  {report.blocks} {formatting.plural('block', report.blocks)} rebuilt",
        *_capped_lines(report),
    ]
    proposals: list[str] = []
    if report.proposed:
        proposals.append(
            f"{report.proposed} {formatting.plural('project', report.proposed)} proposed"
        )
    if report.proposals_refused:
        refused = report.proposals_refused
        proposals.append(
            f"{refused} {formatting.plural('proposal', refused)} refused, left Unassigned"
        )
    if proposals:
        lines.append(f"  {', '.join(proposals)}")
    return lines


def _capped_lines(report: RunReport) -> list[str]:
    if report.capped is None:
        return []
    line = (
        f"  capped: the {report.capped.limit.value} spend cap is reached until"
        f" {formatting.when(report.capped.until)}"
    )
    left = report.windows[WindowOutcome.CAPPED]
    if left:
        line += f"; {left} {formatting.plural('window', left)} left for then"
    return [line]


def gate_lines(gate: StartupGate) -> list[str]:
    since = gate.since
    after = "a wake" if since is None else f"the start or wake at {formatting.when(since)}"
    return [
        f"Waiting for the startup gate after {after}, so no model call before"
        f" {formatting.when(gate.ends_by)} at the latest:",
        *(f"  {wait.value}" for wait in sorted(gate.waits, key=lambda wait: wait.name)),
    ]


def inspect_lines(audit: WindowAudit, *, show_prompt: bool) -> list[str]:
    start, end = audit.start.astimezone(), (audit.start + CLASSIFICATION_WINDOW).astimezone()
    lines = [
        f"Window {start:%Y-%m-%d %H:%M}-{end:%H:%M} (local time), {window_key(audit.start)}",
        *_ledger_lines(audit.record),
    ]
    if audit.run is not None:
        lines += _run_lines(audit.run)
    if not audit.calls:
        lines.append("Calls: none kept for this window")
    for stored in audit.calls:
        lines += _call_lines(stored, show_prompt=show_prompt)
    return lines


def runs_lines(audits: list[RunAudit]) -> list[str]:
    if not audits:
        return ["No classification runs yet."]
    return ["Recent classification runs, newest first:", *(_run_line(a) for a in audits)]


def _ledger_lines(record: WindowRecord | None) -> list[str]:
    if record is None:
        return ["Ledger: no row, so the window is still to do"]
    lines = [f"Ledger: {record.outcome.value} by run {record.run_id}, attempt {record.attempts}"]
    if record.missing_streams:
        lines.append(f"  decided without: {', '.join(record.missing_streams)}")
    label = record.label
    if label is None:
        return lines
    named = formatting.printable(record.project or "Unassigned")
    if record.work_type:
        named += f" · {formatting.printable(record.work_type)}"
    lines += [
        f"  {named}, confidence {label.confidence:.2f}",
        f"  summary: {formatting.printable(label.summary)}",
    ]
    if label.tags:
        lines.append(f"  tags: {', '.join(formatting.printable(tag) for tag in label.tags)}")
    return lines


def _run_lines(run: RunRecord) -> list[str]:
    return [
        f"Run {run.id}: {_status(run)}, started {formatting.when(run.started_at)},"
        f" {run.model}, digest v{run.digest_version or '-'}",
        f"  {_decided(run)} from {formatting.when(run.range_start)} to"
        f" {formatting.when(run.range_end)}",
        f"  {run.totals.input_tokens} input and {run.totals.output_tokens} output tokens,"
        f" ${run.totals.cost:.4f}",
    ]


def _call_lines(stored: StoredCall, *, show_prompt: bool) -> list[str]:
    call = stored.call
    windows = len(call.window_starts)
    usage = (
        "no usage reported"
        if call.input_tokens is None
        else f"{call.input_tokens} input and {call.output_tokens} output tokens,"
        f" ${call.cost or 0:.4f}"
    )
    lines = [
        f"Call {stored.id} (run {call.run_id}) at {formatting.when(call.created_at)}:"
        f" {windows} {formatting.plural('window', windows)},"
        f" {call.latency_ms / 1000:.1f}s, {usage}"
    ]
    messages = prompt_messages(call.prompt)
    if show_prompt:
        lines.append("  prompt:")
        for message in messages:
            lines.append(f"    [{message.role.value}]")
            lines += _indented(message.content, "    ")
    else:
        size = sum(len(message.content) for message in messages)
        lines.append(
            f"  prompt: {len(messages)} {formatting.plural('message', len(messages))},"
            f" {size} characters (--show-prompt prints it)"
        )
    if call.reply is None:
        lines.append("  reply: none, the call brought nothing back")
    else:
        lines += ["  reply:", *_indented(call.reply, "    ")]
    errors = "; ".join(formatting.printable(error) for error in call.errors) or "none"
    return [*lines, f"  errors: {errors}"]


def _run_line(audit: RunAudit) -> str:
    run = audit.run
    did = "work-type suggestion" if run.kind is RunKind.SUGGEST else _decided(run)
    if audit.calls is None:
        calls = "calls pruned"
    else:
        calls = (
            f"{audit.calls.calls} {formatting.plural('call', audit.calls.calls)},"
            f" {audit.calls.failed} failed"
        )
    return (
        f"  run {run.id}  {formatting.when(run.started_at)}  {_status(run)}  {did}"
        f"  {calls}"
        f"  ${run.totals.cost:.4f}"
    )


def _decided(run: RunRecord) -> str:
    windows = run.totals.windows
    total = sum(windows.values())
    shown = f"{total} {formatting.plural('window', total)}"
    return f"{shown} ({_counts(windows)})" if total else shown


def _status(run: RunRecord) -> str:
    return f"{run.status.value} ({run.error})" if run.error else run.status.value


def _counts(windows: Mapping[WindowOutcome, int]) -> str:
    return ", ".join(
        f"{windows[outcome]} {outcome.value}" for outcome in WindowOutcome if windows.get(outcome)
    )


def _indented(text: str, indent: str) -> list[str]:
    return [f"{indent}{formatting.printable(line)}" for line in text.splitlines() or [""]]
