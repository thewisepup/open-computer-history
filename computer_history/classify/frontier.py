from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from computer_history.classify.bootstrap import BootstrapProgress, bootstrap_progress
from computer_history.classify.readiness import Unsettled, readiness
from computer_history.classify.spend import SpendCap
from computer_history.classify.startup import StartupGate, startup_gate
from computer_history.classify.windows import SourceHealth
from computer_history.store.classification import (
    FailedWindows,
    RunKind,
    RunRecord,
    failed_windows,
    recent_runs,
)


@dataclass(frozen=True)
class FrontierState:
    """Where classification stands for status, read from the runs, the ledger, settled time and
    the startup gate while it holds runs."""

    last_run: RunRecord | None
    classified_until: datetime | None
    backlog: int | None
    unsettled: Unsettled | None
    held: StartupGate | None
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
    ready = readiness(conn, now, health, startup_gate(conn, now, health), now - horizon)
    until, backlog, span = None, None, ready.span
    if span is not None:
        backlog = len(ready.pending)
        frontier = ready.pending[0] if ready.pending else span.end
        until = frontier if frontier > span.start else None
    return FrontierState(
        newest[0] if newest else None,
        until,
        backlog,
        ready.unsettled,
        ready.gate if ready.gate.waiting else None,
        failed_windows(conn),
        bootstrap_progress(conn, cap, now),
    )
