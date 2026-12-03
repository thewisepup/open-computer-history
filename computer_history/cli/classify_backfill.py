from __future__ import annotations

import argparse
import logging
import sys

from computer_history.classify import (
    BackfillPlan,
    OpenRouterClient,
    classify_range,
    holding_run_lock,
    plan_backfill,
    read_settings,
    require_api_key,
)
from computer_history.cli import formatting
from computer_history.cli.classify import report_lines, source_health, window_arg
from computer_history.cli.db import opened_store
from computer_history.logs import fields
from computer_history.sources.capture_spool import agent_config_path
from computer_history.store import CLASSIFICATION_WINDOW, Purpose, reopen_failed_windows

CONFIRM_PROMPT = "Label them? [y/N] "

log = logging.getLogger(__name__)


def classify_backfill_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--from",
        dest="range_from",
        metavar="TIME",
        type=window_arg,
        help="where the range starts, as an ISO date or date and time (local unless it carries an"
        " offset or Z)",
    )
    sub.add_argument(
        "--to",
        dest="range_to",
        metavar="TIME",
        type=window_arg,
        help="where the range ends (not included), no later than where the horizon begins",
    )
    sub.add_argument(
        "--retry-failed",
        action="store_true",
        help="clear every failed window's ledger row so the next run tries it again",
    )
    sub.set_defaults(backfill_parser=sub)


def cmd_classify_backfill(args: argparse.Namespace) -> int:
    parser: argparse.ArgumentParser = args.backfill_parser
    ranged = args.range_from is not None or args.range_to is not None
    if args.retry_failed:
        if ranged:
            parser.error("--retry-failed takes no --from or --to")
        return _retry_failed(args)
    if args.range_from is None or args.range_to is None:
        parser.error("give --from and --to, or --retry-failed")
    settings = read_settings(agent_config_path(args.database))
    for problem in settings.problems:
        log.warning("classifier config problem", extra=fields(error=problem))
    key = require_api_key(args.host, args.profile)
    with opened_store(args.database, Purpose.READ) as conn:
        plan = plan_backfill(
            conn,
            start=args.range_from,
            end=args.range_to,
            now=formatting.utc_now(),
            horizon=settings.horizon,
            cap=settings.cap,
        )
    for line in plan_lines(plan):
        print(line)
    for problem in settings.problems:
        print(f"  config problem: {problem}")
    if not plan.windows or plan.capped is not None:
        return 0
    if not _confirmed():
        print("Nothing labelled.")
        return 0
    with (
        holding_run_lock(args.database),
        opened_store(args.database, Purpose.WRITE_EXISTING) as conn,
    ):
        now = formatting.utc_now()
        report = classify_range(
            conn,
            OpenRouterClient(key),
            args.host,
            start=plan.start,
            end=plan.end,
            now=now,
            health=source_health(args, now),
            cap=settings.cap,
        )
    if report is None:
        print(f"Nothing to classify: no time from {_span(plan)} has settled.")
        return 0
    for line in report_lines(report):
        print(line)
    return 0


def plan_lines(plan: BackfillPlan) -> list[str]:
    span = _span(plan)
    if not plan.windows:
        return [f"Nothing to backfill: every window from {span} is decided."]
    windows = plan.windows
    lines = [
        f"Backfill {span}: {windows:,} {formatting.plural('window', windows)}"
        f" ({formatting.duration(windows * CLASSIFICATION_WINDOW.total_seconds())}) still to do",
        f"  estimated cost: at most ${plan.estimate_usd:.2f}, since AFK and empty windows need no"
        " model call",
        f"  counts against the spend cap: ${plan.spend.today_usd:.2f} spent today,"
        f" ${plan.spend.month_usd:.2f} this month; the newest windows go first and the run stops"
        " where the cap would be crossed",
    ]
    if plan.capped is not None:
        lines.append(
            f"  capped: the {plan.capped.limit.value} spend cap is reached until"
            f" {formatting.when(plan.capped.until)}, so nothing can be labelled before then"
        )
    return lines


def _span(plan: BackfillPlan) -> str:
    return f"{formatting.when(plan.start)} to {formatting.when(plan.end)}"


def _confirmed() -> bool:
    print(CONFIRM_PROMPT, end="", flush=True)
    answer = sys.stdin.readline()
    if not answer.endswith("\n"):
        print()
    return answer.strip().lower() in ("y", "yes")


def _retry_failed(args: argparse.Namespace) -> int:
    with (
        holding_run_lock(args.database),
        opened_store(args.database, Purpose.WRITE_EXISTING) as conn,
    ):
        cleared = reopen_failed_windows(conn)
    if not cleared:
        print("No failed windows to retry.")
        return 0
    print(
        f"Cleared {cleared:,} failed {formatting.plural('window', cleared)}: the next"
        " `classify --once` tries those inside the horizon again, `classify-backfill` those"
        " before it."
    )
    return 0
