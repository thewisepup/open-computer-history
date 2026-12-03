from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from computer_history.classify.windows import (
    SETTLED_STREAMS,
    STARTUP_WAIT,
    SourceHealth,
    SpoolState,
    spool_state,
)
from computer_history.sources.capture_spool import SLEPT_KIND, WOKE_KIND, newest_stored
from computer_history.store import get_progress

FIRST_MINUTES = timedelta(minutes=10)


@dataclass(frozen=True)
class StartupGate:
    """The newest start or wake a run knows of, and whether it still waits for the spool backlog
    or for ActivityWatch to answer since then."""

    since: datetime | None
    spool: bool = False
    activitywatch: bool = False

    @property
    def waiting(self) -> bool:
        return self.spool or self.activitywatch

    @property
    def unmet(self) -> list[str]:
        waits = (("spool backlog", self.spool), ("ActivityWatch", self.activitywatch))
        return [name for name, wait in waits if wait]

    def just_started(self, now: datetime) -> bool:
        """Whether the instant falls in the first minutes after the start or wake."""
        return self.since is not None and now - self.since < FIRST_MINUTES


def started_at(conn: sqlite3.Connection, now: datetime, health: SourceHealth) -> datetime | None:
    """The newest start or wake: the newest stored woke record or the running watchdog's start,
    whichever is later."""
    woke = newest_stored(conn, until=now, kind=WOKE_KIND)
    found = [at for at in (None if woke is None else woke[0], health.watching_since) if at]
    return max(found, default=None)


def startup_gate(conn: sqlite3.Connection, now: datetime, health: SourceHealth) -> StartupGate:
    """What a run waits for after the newest start or wake: records from before it, or the wake's
    own, still in the spool, and ActivityWatch silent since it for under 30 minutes."""
    since = started_at(conn, now, health)
    stored = newest_stored(conn, until=now)
    behind = stored is not None and (
        stored[1] == SLEPT_KIND or (since is not None and stored[0] < since)
    )
    unstored = spool_state(health.spool, now, since) in (SpoolState.WAITING, SpoolState.OPEN)
    return StartupGate(
        since,
        spool=behind and unstored,
        activitywatch=since is not None and _silent_since(conn, since, now),
    )


def _silent_since(conn: sqlite3.Connection, since: datetime, now: datetime) -> bool:
    moved = [
        progress.advanced_at
        for stream in SETTLED_STREAMS
        if (progress := get_progress(conn, stream)) is not None
        and progress.settled_until is not None
    ]
    return bool(moved) and max(moved) < since and now - since < STARTUP_WAIT
