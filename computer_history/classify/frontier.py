from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime

from computer_history.classify.windows import SourceHealth, pending_windows, settled_range
from computer_history.store import FailedWindows, RunRecord, failed_windows, recent_runs


@dataclass(frozen=True)
class FrontierState:
    """Where classification stands: the last run, where settled time stops being classified and
    how many windows are still to do (None when nothing has settled), and the failed windows no
    run tries again."""

    last_run: RunRecord | None
    classified_until: datetime | None
    backlog: int | None
    failed: FailedWindows | None


def frontier_state(conn: sqlite3.Connection, now: datetime, health: SourceHealth) -> FrontierState:
    """Read where classification stands, writing nothing."""
    newest = recent_runs(conn, 1)
    until, backlog = None, None
    span = settled_range(conn, now, health)
    if span is not None:
        pending = pending_windows(conn, span.start, span.end)
        backlog = len(pending)
        frontier = pending[0] if pending else span.end
        until = frontier if frontier > span.start else None
    return FrontierState(newest[0] if newest else None, until, backlog, failed_windows(conn))
