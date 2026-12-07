from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from computer_history.classify.bootstrap import BootstrapProgress, bootstrap_progress
from computer_history.classify.spend import SpendCap
from computer_history.classify.startup import startup_gate
from computer_history.classify.windows import (
    SETTLED_STREAMS,
    SourceHealth,
    pending_windows,
    settled_range,
)
from computer_history.store import get_progress
from computer_history.store.classification import (
    FailedWindows,
    RunKind,
    RunRecord,
    failed_windows,
    recent_runs,
)


class Unsettled(Enum):
    """Why no settled window is there to take: none has settled, or all are past the horizon."""

    NOTHING = "nothing"
    BEFORE_HORIZON = "before horizon"


@dataclass(frozen=True)
class FrontierState:
    """Where classification stands for status, read from the runs, the ledger and settled time."""

    last_run: RunRecord | None
    classified_until: datetime | None
    backlog: int | None
    unsettled: Unsettled | None
    failed: FailedWindows | None
    bootstrap: BootstrapProgress | None


def frontier_state(
    conn: sqlite3.Connection,
    now: datetime,
    health: SourceHealth,
    horizon: timedelta,
    cap: SpendCap,
) -> FrontierState:
    """Read where classification stands, writing nothing."""
    newest = recent_runs(conn, 1, RunKind.CLASSIFY)
    until, backlog, unsettled = None, None, None
    since = startup_gate(conn, now, health).since
    span = settled_range(conn, now, health, since, now - horizon)
    if span is None:
        unsettled = _unsettled(conn, now, horizon)
    else:
        pending = pending_windows(conn, span.start, span.end)
        backlog = len(pending)
        frontier = pending[0] if pending else span.end
        until = frontier if frontier > span.start else None
    return FrontierState(
        newest[0] if newest else None,
        until,
        backlog,
        unsettled,
        failed_windows(conn),
        bootstrap_progress(conn, cap, now),
    )


def _unsettled(conn: sqlite3.Connection, now: datetime, horizon: timedelta) -> Unsettled:
    settled = [
        progress.settled_until
        for stream in SETTLED_STREAMS
        if (progress := get_progress(conn, stream)) is not None
        and progress.settled_until is not None
    ]
    if settled and min(settled) <= now - horizon:
        return Unsettled.BEFORE_HORIZON
    return Unsettled.NOTHING
