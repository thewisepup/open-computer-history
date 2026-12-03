from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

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
from computer_history.store import first_observation_at, grid_floor, windows_to_do

LOCAL_MINUTE = "%Y-%m-%dT%H:%M"


class BackfillRefused(CommandFailed):
    """The range is empty or reaches into the horizon, which the hourly run labels."""


@dataclass(frozen=True)
class BackfillPlan:
    """A backfill's range on the grid, cut to where history begins, the windows still to do in
    it, what labelling them costs at most, and the spend cap they would count against."""

    start: datetime
    end: datetime
    windows: int
    estimate_usd: float
    spend: Spend
    capped: Capped | None


def horizon_start(now: datetime, horizon: timedelta) -> datetime:
    """The start of the oldest window the hourly run takes."""
    return grid_floor(now - horizon)


def plan_backfill(
    conn: sqlite3.Connection,
    *,
    start: datetime,
    end: datetime,
    now: datetime,
    horizon: timedelta,
    cap: SpendCap,
) -> BackfillPlan:
    """What labelling the windows from start to end would take, writing nothing; refused when the
    range is empty or ends inside the horizon."""
    start, end = grid_floor(start), grid_floor(end)
    newest = horizon_start(now, horizon)
    if end > newest:
        raise BackfillRefused(
            f"the range must end by {newest.astimezone():%Y-%m-%d %H:%M}, where the"
            f" {horizon.days}-day horizon the hourly run labels begins"
        )
    if start >= end:
        raise BackfillRefused("--from must be at least one 5-minute window before --to")
    first = first_observation_at(conn, SETTLED_STREAMS)
    start = start if first is None else max(start, grid_floor(first))
    windows = 0 if first is None or start >= end else windows_to_do(conn, start, end)
    return BackfillPlan(
        start,
        end,
        windows,
        call_estimate(conn, windows, now),
        spend(conn, now),
        current_cap(conn, cap, now),
    )


def backfill_command(start: datetime, end: datetime) -> str:
    return (
        f"computer-history classify-backfill --from {start.astimezone():{LOCAL_MINUTE}}"
        f" --to {end.astimezone():{LOCAL_MINUTE}}"
    )
