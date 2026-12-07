from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from computer_history.classify.startup import StartupGate, startup_gate
from computer_history.classify.windows import (
    SettledSpan,
    SourceHealth,
    pending_windows,
    settled_range,
    settled_streams,
)
from computer_history.store import late_windows


class Unsettled(Enum):
    """Why no settled window is there to take: none has settled, or all are past the horizon."""

    NOTHING = "nothing"
    BEFORE_HORIZON = "before horizon"


@dataclass(frozen=True)
class Readiness:
    """What classification can take now: the startup gate, the settled span or why there is
    none, and in it the windows still to do and the others late data has reached."""

    gate: StartupGate
    span: SettledSpan | None
    unsettled: Unsettled | None = None
    pending: tuple[datetime, ...] = ()
    late: tuple[datetime, ...] = ()


def readiness(
    conn: sqlite3.Connection, now: datetime, health: SourceHealth, earliest: datetime
) -> Readiness:
    """Read what classification can take now from the window holding the earliest instant on,
    writing nothing."""
    gate = startup_gate(conn, now, health)
    span = settled_range(conn, now, health, gate.since, earliest)
    if span is None:
        return Readiness(gate, None, _unsettled(conn, earliest))
    pending = tuple(pending_windows(conn, span.start, span.end))
    fresh = set(pending)
    late = tuple(s for s in late_windows(conn, span.start, span.end) if s not in fresh)
    return Readiness(gate, span, None, pending, late)


def _unsettled(conn: sqlite3.Connection, earliest: datetime) -> Unsettled:
    settled = [settled.until for settled in settled_streams(conn)]
    if settled and min(settled) <= earliest:
        return Unsettled.BEFORE_HORIZON
    return Unsettled.NOTHING
