from __future__ import annotations

import shlex
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from computer_history.classify.spend import (
    Capped,
    Spend,
    SpendCap,
    call_estimate,
    current_cap,
    spend,
)
from computer_history.classify.windows import SETTLED_STREAMS
from computer_history.failures import CommandFailed
from computer_history.store import Profile, default_db_path, first_observation_at
from computer_history.store.classification import failed_window_count, grid_floor, windows_to_do


class PastHorizonRefused(CommandFailed):
    """The range is empty or reaches into the horizon, which the hourly run labels."""


@dataclass(frozen=True)
class WindowsToDo:
    """The windows still to do in a span cut to where history begins, and their most cost."""

    start: datetime
    end: datetime
    windows: int
    estimate_usd: float


@dataclass(frozen=True)
class PastHorizonPlan:
    """A classification backfill's range on the grid, what is still to do in it (None when
    history begins after it), and the spend cap it counts against."""

    start: datetime
    end: datetime
    to_do: WindowsToDo | None
    spend: Spend
    capped: Capped | None


@dataclass(frozen=True)
class FailedToRetry:
    """The failed windows --retry-failed would clear, and what asking again costs at most."""

    windows: int
    estimate_usd: float


def failed_to_retry(conn: sqlite3.Connection, now: datetime) -> FailedToRetry:
    windows = failed_window_count(conn)
    return FailedToRetry(windows, call_estimate(conn, windows, now))


def horizon_start(now: datetime, horizon: timedelta) -> datetime:
    """The start of the oldest window the hourly run takes."""
    return grid_floor(now - horizon)


def to_do_before(
    conn: sqlite3.Connection, start: datetime | None, end: datetime, now: datetime
) -> WindowsToDo | None:
    """The windows still to do from start (where history begins when None) to the grid end."""
    first = first_observation_at(conn, SETTLED_STREAMS)
    if first is None:
        return None
    start = grid_floor(first) if start is None else max(grid_floor(start), grid_floor(first))
    if start >= end:
        return None
    windows = windows_to_do(conn, start, end)
    return WindowsToDo(start, end, windows, call_estimate(conn, windows, now))


def plan_past_horizon(
    conn: sqlite3.Connection,
    *,
    start: datetime,
    end: datetime,
    now: datetime,
    horizon: timedelta,
    cap: SpendCap,
) -> PastHorizonPlan:
    """What labelling the windows from start to end would take, writing nothing."""
    start, end = grid_floor(start), grid_floor(end)
    newest = horizon_start(now, horizon)
    if end > newest:
        raise PastHorizonRefused(
            f"the range must end by {newest.astimezone():%Y-%m-%d %H:%M}, where the"
            f" {horizon.days}-day horizon the hourly run labels begins"
        )
    if start >= end:
        raise PastHorizonRefused("--from must be at least one 5-minute window before --to")
    return PastHorizonPlan(
        start,
        end,
        to_do_before(conn, start, end, now),
        spend(conn, now),
        current_cap(conn, cap, now),
    )


def backfill_command(start: datetime, end: datetime, db_path: Path, profile: Profile) -> str:
    """The classify-backfill command for the span, naming the database unless it is the default."""
    database = (
        "" if db_path == default_db_path(profile) else f" --db-path {shlex.quote(str(db_path))}"
    )
    return (
        f"computer-history classify-backfill{database}"
        f" --from {start.astimezone().isoformat(timespec='minutes')}"
        f" --to {end.astimezone().isoformat(timespec='minutes')}"
    )
