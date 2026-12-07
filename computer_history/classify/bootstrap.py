from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from computer_history.classify.spend import (
    UNMEASURED_COST_PER_WINDOW_USD,
    Reserve,
    Spend,
    SpendCap,
    call_estimate,
    capped_until,
    fresh_reserve,
    limit_reached,
    period_start,
    relabel_cap,
    spend,
    window_means,
)
from computer_history.store.classification import (
    CapLimit,
    bootstrap_relabel,
    queue_bootstrap,
    relabel_extent,
)

ASK_ABOVE_USD = 2.0
MAX_DAYS_AT_CAP = 3650


class BootstrapOffer(Enum):
    ALREADY_QUEUED = "already-queued"
    QUEUED = "queued"
    DECLINED = "declined"


@dataclass(frozen=True)
class BootstrapEstimate:
    """What the bootstrap re-label would cost now: its windows, their tokens (None before any
    window was sent) and price, and the days it takes within what the spend cap leaves it (None
    when that is never)."""

    windows: int
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float
    days_at_cap: int | None


@dataclass(frozen=True)
class BootstrapProgress:
    """How many of the bootstrap re-label's local days are done, both None while it waits for its
    first run, and whether the spend cap leaves it nothing past the reserve for fresh windows,
    so it cannot move."""

    days_done: int | None
    days_total: int | None
    starved: bool


def offer_bootstrap(
    conn: sqlite3.Connection,
    cap: SpendCap,
    now: datetime,
    *,
    announce: Callable[[BootstrapEstimate], None],
    confirm: Callable[[], bool],
    yes: bool,
) -> BootstrapOffer:
    """Queue the bootstrap re-label unless one ever was, after announcing its estimate, and above
    $2 only when confirmed or yes was given in advance."""
    if bootstrap_relabel(conn) is not None:
        return BootstrapOffer.ALREADY_QUEUED
    estimate = bootstrap_estimate(conn, cap, now)
    announce(estimate)
    if estimate.cost_usd > ASK_ABOVE_USD and not yes and not confirm():
        return BootstrapOffer.DECLINED
    queue_bootstrap(conn, now=now)
    return BootstrapOffer.QUEUED


def bootstrap_estimate(conn: sqlite3.Connection, cap: SpendCap, now: datetime) -> BootstrapEstimate:
    """The bootstrap re-label's estimate from the mean cost and tokens per window sent over the
    last week, with no network call."""
    windows = relabel_extent(conn).windows
    means = window_means(conn, now)
    cost = windows * (UNMEASURED_COST_PER_WINDOW_USD if means is None else means.cost)
    days = days_at_cap(cost, cap, fresh_reserve(conn, now), spend(conn, now), now)
    if means is None:
        return BootstrapEstimate(windows, None, None, cost, days)
    return BootstrapEstimate(
        windows,
        round(windows * means.input_tokens),
        round(windows * means.output_tokens),
        cost,
        days,
    )


def days_at_cap(
    cost: float, cap: SpendCap, reserve: Reserve, spent: Spend, now: datetime
) -> int | None:
    """The local days, today first, a re-label takes to spend the cost within the limits it stops
    at, fresh windows spending their reserve each day, or None when it never finishes."""
    at = period_start(CapLimit.DAILY, now)
    today, month, left, days = spent.today_usd, spent.month_usd, cost, 0
    while left > 0:
        if days == MAX_DAYS_AT_CAP:
            return None
        days += 1
        limits = relabel_cap(cap, reserve, at)
        used = min(left, max(0.0, min(limits.daily_usd - today, limits.monthly_usd - month)))
        left -= used
        following = capped_until(CapLimit.DAILY, at)
        if period_start(CapLimit.MONTHLY, following) != period_start(CapLimit.MONTHLY, at):
            month = 0.0
        else:
            month += used + reserve.fresh_daily_usd
        today, at = 0.0, following
    return days


def bootstrap_progress(
    conn: sqlite3.Connection, cap: SpendCap, now: datetime
) -> BootstrapProgress | None:
    """The bootstrap re-label's progress, or None when none is queued or it is finished; starved
    when a one-window call would cross its limits even on a day and month with nothing spent."""
    bootstrap = bootstrap_relabel(conn)
    if bootstrap is None or bootstrap.finished_at is not None:
        return None
    limits = relabel_cap(cap, fresh_reserve(conn, now), now)
    starved = limit_reached(limits, Spend(0.0, 0.0), call_estimate(conn, 1, now)) is not None
    start, end, done_from = bootstrap.range_start, bootstrap.range_end, bootstrap.done_from
    if start is None or end is None or done_from is None:
        return BootstrapProgress(None, None, starved)
    last = end.astimezone().date()
    total = (last - start.astimezone().date()).days + 1
    done = 0 if done_from >= end else (last - done_from.astimezone().date()).days + 1
    return BootstrapProgress(done, total, starved)
