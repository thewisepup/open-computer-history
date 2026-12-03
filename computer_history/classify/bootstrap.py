from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta

from computer_history.classify.spend import (
    UNMEASURED_COST_PER_WINDOW_USD,
    Spend,
    SpendCap,
    spend,
    window_means,
)
from computer_history.store import bootstrap_relabel, relabel_windows

ASK_ABOVE_USD = 2.0
MAX_DAYS_AT_CAP = 3650


@dataclass(frozen=True)
class BootstrapEstimate:
    """What the bootstrap re-label would cost now: its windows, their tokens (None before any
    window was sent) and price, and how many days it takes spending at the cap."""

    windows: int
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float
    days_at_cap: int


@dataclass(frozen=True)
class BootstrapProgress:
    """How many of the bootstrap re-label's local days are done, both None while it waits for its
    first run."""

    days_done: int | None
    days_total: int | None


def bootstrap_estimate(conn: sqlite3.Connection, cap: SpendCap, now: datetime) -> BootstrapEstimate:
    """The bootstrap re-label's estimate from the mean cost and tokens per window sent over the
    last week, with no network call."""
    windows = len(relabel_windows(conn))
    means = window_means(conn, now)
    if means is None:
        cost = windows * UNMEASURED_COST_PER_WINDOW_USD
        return BootstrapEstimate(
            windows, None, None, cost, days_at_cap(cost, cap, spend(conn, now), now)
        )
    cost = windows * means.cost
    return BootstrapEstimate(
        windows,
        round(windows * means.input_tokens),
        round(windows * means.output_tokens),
        cost,
        days_at_cap(cost, cap, spend(conn, now), now),
    )


def days_at_cap(cost: float, cap: SpendCap, spent: Spend, now: datetime) -> int:
    """The local days, today first, it takes to spend the cost at the daily and monthly limits,
    counting a day the monthly limit leaves no room in."""
    day = now.astimezone().date()
    today, month, left, days = spent.today_usd, spent.month_usd, cost, 0
    while left > 0 and days < MAX_DAYS_AT_CAP:
        days += 1
        room = max(0.0, min(cap.daily_usd - today, cap.monthly_usd - month))
        used = min(room, left)
        left -= used
        month += used
        following = day + timedelta(days=1)
        if following.month != day.month:
            month = 0.0
        today, day = 0.0, following
    return days


def bootstrap_progress(conn: sqlite3.Connection) -> BootstrapProgress | None:
    """The bootstrap re-label's progress, or None when none is queued or it is finished."""
    bootstrap = bootstrap_relabel(conn)
    if bootstrap is None or bootstrap.finished_at is not None:
        return None
    start, end, done_from = bootstrap.range_start, bootstrap.range_end, bootstrap.done_from
    if start is None or end is None or done_from is None:
        return BootstrapProgress(None, None)
    last = end.astimezone().date()
    total = (last - start.astimezone().date()).days + 1
    done = 0 if done_from >= end else (last - done_from.astimezone().date()).days + 1
    return BootstrapProgress(done, total)
