"""The bootstrap re-label: queued once, started by the next classification run over the labelled
windows decided until then, and done a local day at a time from the newest."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from computer_history.store.blocks import BlockStatus
from computer_history.store.db import transaction
from computer_history.store.ledger import CLASSIFICATION_WINDOW, WindowOutcome
from computer_history.store.timefmt import to_utc, utc_iso


@dataclass(frozen=True)
class BootstrapRelabel:
    """The bootstrap re-label as stored: the span and the last run it re-labels once started, and
    where the windows from there to the span's end are done."""

    queued_at: datetime
    started_at: datetime | None = None
    through_run: int | None = None
    range_start: datetime | None = None
    range_end: datetime | None = None
    done_from: datetime | None = None
    finished_at: datetime | None = None


@dataclass(frozen=True)
class RelabelWindow:
    start: datetime
    missing_streams: tuple[str, ...]


_BEFORE_ANY, _AFTER_ANY = "", "~"
_COLUMNS = "queued_at, started_at, through_run, range_start, range_end, done_from, finished_at"

_RELABEL_WINDOWS = f"""
SELECT w.window_start, w.missing_sources FROM classification_windows AS w
WHERE w.outcome = '{WindowOutcome.LABELLED.value}'
AND (:through_run IS NULL OR w.run_id <= :through_run)
AND w.window_start >= :start AND w.window_start < :end
AND NOT EXISTS (
  SELECT 1 FROM blocks AS b
  WHERE b.status = '{BlockStatus.CORRECTED.value}' AND b.started_at <= w.window_start
    AND b.ended_at >= strftime('%Y-%m-%dT%H:%M:%S', w.window_start,
      '+{int(CLASSIFICATION_WINDOW.total_seconds())} seconds') || '.000000Z')
ORDER BY w.window_start
"""


def bootstrap_relabel(conn: sqlite3.Connection) -> BootstrapRelabel | None:
    """The bootstrap re-label, or None while none was queued."""
    row = conn.execute(f"SELECT {_COLUMNS} FROM bootstrap_relabel").fetchone()
    if row is None:
        return None
    queued_at, started_at, through_run, range_start, range_end, done_from, finished_at = row
    return BootstrapRelabel(
        to_utc(queued_at),
        _instant(started_at),
        through_run,
        _instant(range_start),
        _instant(range_end),
        _instant(done_from),
        _instant(finished_at),
    )


def queue_bootstrap(conn: sqlite3.Connection, *, now: datetime) -> None:
    """Queue the bootstrap re-label unless one ever was."""
    conn.execute(
        "INSERT INTO bootstrap_relabel (id, queued_at) VALUES (1, ?) ON CONFLICT (id) DO NOTHING",
        (utc_iso(now),),
    )


def start_bootstrap(conn: sqlite3.Connection, *, now: datetime) -> BootstrapRelabel:
    """Start the queued bootstrap re-label over the labelled windows every run so far decided,
    finished at once when there are none."""
    stamp = utc_iso(now)
    with transaction(conn):
        [through_run] = conn.execute("SELECT MAX(id) FROM classification_runs").fetchone()
        windows = [] if through_run is None else relabel_windows(conn, through_run=through_run)
        first = utc_iso(windows[0].start) if windows else None
        conn.execute(
            "UPDATE bootstrap_relabel SET started_at = ?, through_run = ?, range_start = ?,"
            " range_end = ?, done_from = ?, finished_at = ?",
            (stamp, through_run, first, stamp, stamp, None if windows else stamp),
        )
    started = bootstrap_relabel(conn)
    if started is None:
        raise RuntimeError("the bootstrap re-label was started without being queued")
    return started


def bootstrap_done_from(conn: sqlite3.Connection, done_from: datetime, *, now: datetime) -> None:
    """Record that the windows from the instant on are done, finishing the bootstrap re-label once
    that reaches its start."""
    conn.execute(
        "UPDATE bootstrap_relabel SET done_from = :done,"
        " finished_at = CASE WHEN :done <= range_start THEN :now END",
        {"done": utc_iso(done_from), "now": utc_iso(now)},
    )


def relabel_windows(
    conn: sqlite3.Connection,
    *,
    through_run: int | None = None,
    start: datetime | None = None,
    end: datetime | None = None,
) -> list[RelabelWindow]:
    """The labelled windows a re-label takes, oldest first: those in the span decided by the run
    or an earlier one, leaving out any a corrected block wholly holds."""
    rows = conn.execute(
        _RELABEL_WINDOWS,
        {
            "through_run": through_run,
            "start": _BEFORE_ANY if start is None else utc_iso(start),
            "end": _AFTER_ANY if end is None else utc_iso(end),
        },
    )
    return [
        RelabelWindow(to_utc(window_start), tuple(json.loads(missing)) if missing else ())
        for window_start, missing in rows
    ]


def _instant(value: str | None) -> datetime | None:
    return None if value is None else to_utc(value)
