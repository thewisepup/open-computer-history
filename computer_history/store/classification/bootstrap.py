"""The bootstrap re-label: queued once, started by the next classification run over the labelled
windows decided until then, and done a local day at a time from the newest."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from computer_history.store.classification.blocks import BlockStatus
from computer_history.store.classification.ledger import CLASSIFICATION_WINDOW, WindowOutcome
from computer_history.store.db import transaction
from computer_history.store.timefmt import to_utc, utc_iso


@dataclass(frozen=True)
class BootstrapRelabel:
    """The stored bootstrap re-label. Once started it covers range_start to range_end, re-labels
    the windows decided by through_run or an earlier run, and is done from done_from on."""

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


@dataclass(frozen=True)
class RelabelExtent:
    """How many windows a re-label takes, and the oldest one's start."""

    windows: int
    oldest: datetime | None


_COLUMNS = "queued_at, started_at, through_run, range_start, range_end, done_from, finished_at"

_RELABEL_FROM = f"""
FROM classification_windows AS w
WHERE w.outcome = '{WindowOutcome.LABELLED.value}'
AND (:through_run IS NULL OR w.run_id <= :through_run)
AND NOT EXISTS (
  SELECT 1 FROM blocks AS b
  WHERE b.status = '{BlockStatus.CORRECTED.value}' AND b.started_at <= w.window_start
    AND b.ended_at >= strftime('%Y-%m-%dT%H:%M:%S', w.window_start,
      '+{int(CLASSIFICATION_WINDOW.total_seconds())} seconds') || '.000000Z')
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
        oldest = None if through_run is None else relabel_extent(conn, through_run).oldest
        conn.execute(
            "UPDATE bootstrap_relabel SET started_at = ?, through_run = ?, range_start = ?,"
            " range_end = ?, done_from = ?, finished_at = ?",
            (
                stamp,
                through_run,
                None if oldest is None else utc_iso(oldest),
                stamp,
                stamp,
                stamp if oldest is None else None,
            ),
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


def relabel_extent(conn: sqlite3.Connection, through_run: int | None = None) -> RelabelExtent:
    """How many labelled windows a re-label takes, those decided by the run or an earlier one (all
    of them for None), leaving out any a corrected block wholly holds."""
    count, oldest = conn.execute(
        f"SELECT COUNT(*), MIN(w.window_start) {_RELABEL_FROM}", {"through_run": through_run}
    ).fetchone()
    return RelabelExtent(count, _instant(oldest))


def relabel_windows(
    conn: sqlite3.Connection, through_run: int, start: datetime, end: datetime
) -> list[RelabelWindow]:
    """The labelled windows in the span a re-label takes, oldest first: those decided by the run
    or an earlier one, leaving out any a corrected block wholly holds."""
    rows = conn.execute(
        f"SELECT w.window_start, w.missing_sources {_RELABEL_FROM}"
        " AND w.window_start >= :start AND w.window_start < :end ORDER BY w.window_start",
        {"through_run": through_run, "start": utc_iso(start), "end": utc_iso(end)},
    )
    return [
        RelabelWindow(to_utc(window_start), tuple(json.loads(missing)) if missing else ())
        for window_start, missing in rows
    ]


def _instant(value: str | None) -> datetime | None:
    return None if value is None else to_utc(value)
