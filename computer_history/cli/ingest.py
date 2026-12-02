from __future__ import annotations

import argparse
import logging
import sys
from functools import partial
from pathlib import Path

from computer_history.cli import formatting
from computer_history.cli.db import db_busy_hint, store_unavailable
from computer_history.cli.sources import source_failed, unavailable_on
from computer_history.host import Host, HostError
from computer_history.logs import fields
from computer_history.sources import (
    POLL_INTERVAL_SECONDS,
    ActivityWatch,
    AWClient,
    CaptureSpool,
    CycleReporter,
    CycleSummary,
    FailureKind,
    FailureStreak,
    HealthFile,
    IngestOutcome,
    StreakAlert,
    StreamFailure,
    poll,
    resolve_spool_path,
    watch,
)
from computer_history.store import Purpose, SpoolHold, open_store

log = logging.getLogger(__name__)

BUG_HINT = "This is a bug: `computer-history logs --level error` shows its traceback."


def cmd_ingest(args: argparse.Namespace) -> int:
    db_path: Path = args.database
    spool_path = resolve_spool_path(args.spool_path, db_path, args.profile)
    hold = SpoolHold.beside(db_path)
    sources = [ActivityWatch(AWClient(args.aw_url)), CaptureSpool(spool_path, hold=hold)]
    store = open_store(db_path, Purpose.WRITE)
    conn = store.conn
    if conn is None:
        return store_unavailable(store)
    with store:
        if args.watch:
            streak = FailureStreak(HealthFile.beside(db_path), notify=partial(_notify, args.host))
            log.info(
                "watching (Ctrl-C to stop)",
                extra=fields(
                    aw_url=args.aw_url,
                    spool=str(spool_path),
                    db=str(db_path),
                    interval_s=POLL_INTERVAL_SECONDS,
                ),
            )
            if hold.active:
                log.info("spool files are kept until a cycle is ok (%s is there)", hold.path)
            try:
                watch(
                    conn,
                    sources,
                    report=CycleReporter(cycle_line, streak=streak),
                    clock=formatting.utc_now,
                    hold=hold,
                )
            except KeyboardInterrupt:
                log.info("stopped")
            return 0
        summary = poll(conn, sources, now=formatting.utc_now())
    CycleReporter(cycle_line, shown=True)(summary)
    code = _print_summary(summary, f"{args.aw_url} and {spool_path}", db_path)
    if hold.active:
        print(f"  spool files kept: {hold.path} holds their deletion while an update runs")
    return code


def _notify(host: Host, alert: StreakAlert) -> None:
    try:
        host.notify(alert.message)
    except HostError as exc:
        log.warning("notification not shown", extra=fields(error=str(exc)))


def cycle_line(summary: CycleSummary) -> str:
    done = "; ".join(
        f"{name} +{o.inserted} ({o.skipped} dup, {o.held_back} held{_rejected(o, ', ')})"
        for name, o in summary.outcomes.items()
    )
    if summary.ok:
        return done
    failed = "; ".join(
        f"ingest failed{_on(failure)}: {_reason(failure)}" for failure in summary.failures
    )
    return f"{done}; then {failed}" if done else failed


def _print_summary(summary: CycleSummary, read_from: str, db_path: Path) -> int:
    if summary.outcomes or summary.ok:
        print(f"Ingested from {read_from} into {db_path}")
    if summary.ok and set(summary.outcomes).isdisjoint(ActivityWatch.projectors):
        print("  no ActivityWatch sources found (no window, AFK or web buckets)")
    width = max((len(name) for name in summary.outcomes), default=0)
    for name, o in summary.outcomes.items():
        print(
            f"  {name:<{width}}  inserted {o.inserted:>6,}  skipped {o.skipped:>6,}"
            f"  held back {o.held_back:>3,}{_rejected(o, '  ')}"
        )
    for failure in summary.failures:
        if failure.kind is FailureKind.SOURCE:
            source_failed(failure.error, stream=failure.stream)
            continue
        print(f"error{_on(failure)}: {_reason(failure)}", file=sys.stderr)
        if failure.kind is FailureKind.UNEXPECTED:
            print(BUG_HINT, file=sys.stderr)
        elif failure.kind is not FailureKind.ADAPTER:
            print(db_busy_hint(db_path), file=sys.stderr)
    return 0 if summary.ok else 1


def _rejected(outcome: IngestOutcome, separator: str) -> str:
    return f"{separator}rejected {outcome.rejected:,}" if outcome.rejected else ""


def _on(failure: StreamFailure) -> str:
    if failure.kind is FailureKind.SOURCE:
        return unavailable_on(failure.stream)
    return f" on {failure.stream}" if failure.stream else ""


def _reason(failure: StreamFailure) -> str:
    if failure.kind in (FailureKind.DATABASE_BUSY, FailureKind.DATABASE):
        return f"database error: {failure.error}"
    return failure.error
