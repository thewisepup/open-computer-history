from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from computer_history.classify.windows import (
    SETTLED_STREAMS,
    STALLED_AFTER,
    STARTUP_WAIT,
    SourceHealth,
)
from computer_history.sources.capture_spool import (
    RecordKind,
    SpoolBacklog,
    SpoolError,
    newest_stored,
    spool_backlog,
    stored_records,
)
from computer_history.store import get_progress

STARTUP_GRACE = timedelta(minutes=10)


class GateWait(Enum):
    """What the startup gate waits for."""

    SPOOL = "records from before the start or wake, or the wake's own, are still in the spool"
    ACTIVITYWATCH = "ActivityWatch has not answered since the start or wake"


@dataclass(frozen=True)
class StartupGate:
    """The newest start or wake a run knows of, what a run still waits for after it, and when it
    stops waiting at the latest."""

    since: datetime | None
    waits: frozenset[GateWait] = frozenset()
    ends_by: datetime | None = None

    @property
    def waiting(self) -> bool:
        return bool(self.waits)

    def just_started(self, now: datetime) -> bool:
        """Whether the instant falls in the first minutes after the start or wake."""
        return self.since is not None and now - self.since < STARTUP_GRACE


def startup_gate(conn: sqlite3.Connection, now: datetime, health: SourceHealth) -> StartupGate:
    """What a run waits for in the half hour after the newest start or wake: records from before
    it, or the wake's own, still in the spool, and ActivityWatch to answer since."""
    try:
        backlog: SpoolBacklog | None = spool_backlog(health.spool)
    except SpoolError:
        backlog = None
    spooled_wake = None
    newest = None if backlog is None else backlog.newest
    if newest is not None and newest[1] == RecordKind.WOKE and newest[0] <= now:
        spooled_wake = newest[0]
    since = _started_at(conn, now, health, spooled_wake)
    ends: dict[GateWait, datetime] = {}
    spool_from = _spool_wait_from(conn, now, backlog, since, spooled_wake)
    if spool_from is not None and health.agent_dead_since is None:
        ends[GateWait.SPOOL] = spool_from + STARTUP_WAIT
    if since is not None and _silent_since(conn, since):
        ends[GateWait.ACTIVITYWATCH] = since + STARTUP_WAIT
    waits = {wait: end for wait, end in ends.items() if now < end}
    return StartupGate(since, frozenset(waits), max(waits.values(), default=None))


def _started_at(
    conn: sqlite3.Connection,
    now: datetime,
    health: SourceHealth,
    spooled_wake: datetime | None,
) -> datetime | None:
    """The newest start or wake: a woke record, stored in the last two hours or newest in the
    spool, or the running watchdog's start."""
    recent = stored_records(conn, now - STALLED_AFTER, now)
    stored_wake = max((r.at for r in recent if r.kind == RecordKind.WOKE), default=None)
    found = [at for at in (stored_wake, spooled_wake, health.watching_since) if at is not None]
    return max(found, default=None)


def _spool_wait_from(
    conn: sqlite3.Connection,
    now: datetime,
    backlog: SpoolBacklog | None,
    since: datetime | None,
    spooled_wake: datetime | None,
) -> datetime | None:
    """Since when the spool holds the wake's records or files from before the start, or None."""
    if backlog is None or not backlog.unstored:
        return None
    stored = newest_stored(conn, until=now)
    if stored is not None and stored[1] == RecordKind.SLEPT:
        return max(stored[0], since or stored[0])
    if spooled_wake is not None:
        return spooled_wake
    finished = backlog.oldest_finished_at
    if since is not None and finished is not None and finished < since:
        return since
    return None


def _silent_since(conn: sqlite3.Connection, since: datetime) -> bool:
    moved = [
        progress.advanced_at
        for stream in SETTLED_STREAMS
        if (progress := get_progress(conn, stream)) is not None
        and progress.settled_until is not None
    ]
    return bool(moved) and max(moved) < since
