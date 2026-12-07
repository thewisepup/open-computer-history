from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from computer_history.classify.prompt import MAX_BATCH_WINDOWS
from computer_history.store.classification import (
    CLASSIFICATION_WINDOW,
    CapLimit,
    SentWindowMeans,
    capped_runs_since,
    cost_per_token,
    run_cost_since,
    sent_window_means,
    sent_windows_since,
)

ESTIMATE_LOOKBACK = timedelta(days=7)
FRESH_DAY_FLOOR = timedelta(hours=8)
UNMEASURED_COST_PER_WINDOW_USD = 0.01
UNMEASURED_COST_PER_TOKEN_USD = 0.000003


@dataclass(frozen=True)
class SpendCap:
    daily_usd: float
    monthly_usd: float


@dataclass(frozen=True)
class Spend:
    """What classification runs started today and this calendar month have spent, local time."""

    today_usd: float
    month_usd: float


@dataclass(frozen=True)
class Reserve:
    """What a re-label leaves of the cap for fresh windows: a day of their cost at last week's
    pace, and a full call, which is what the next run's own cap check needs before its first
    call."""

    fresh_daily_usd: float
    call_usd: float


@dataclass(frozen=True)
class Capped:
    limit: CapLimit
    until: datetime


def spend(conn: sqlite3.Connection, now: datetime) -> Spend:
    return Spend(
        run_cost_since(conn, period_start(CapLimit.DAILY, now)),
        run_cost_since(conn, period_start(CapLimit.MONTHLY, now)),
    )


def window_means(conn: sqlite3.Connection, now: datetime) -> SentWindowMeans | None:
    """The mean cost and tokens of a window sent over the last week, else over all runs, or None
    before any was sent."""
    means = sent_window_means(conn, now - ESTIMATE_LOOKBACK)
    return sent_window_means(conn, None) if means is None else means


def call_estimate(conn: sqlite3.Connection, windows: int, now: datetime) -> float:
    """What a call sending the windows should cost: the mean cost per window sent over the last
    week, else over all runs, or a cautious guess before any was sent."""
    means = window_means(conn, now)
    return windows * (UNMEASURED_COST_PER_WINDOW_USD if means is None else means.cost)


def fresh_reserve(conn: sqlite3.Connection, now: datetime) -> Reserve:
    """The reserve from the windows of the last week sent to the model, per day since the
    earliest of them (a day at least) but never fewer than 8 hours of windows, at the mean cost
    per window."""
    sent = sent_windows_since(conn, now - ESTIMATE_LOOKBACK)
    days = 1.0 if sent.earliest is None else max(1.0, (now - sent.earliest) / timedelta(days=1))
    per_day = max(sent.count / days, FRESH_DAY_FLOOR / CLASSIFICATION_WINDOW)
    return Reserve(
        per_day * call_estimate(conn, 1, now), call_estimate(conn, MAX_BATCH_WINDOWS, now)
    )


def relabel_cap(cap: SpendCap, reserve: Reserve, at: datetime) -> SpendCap:
    """The limits a re-label stops at: the day's less a day of fresh windows and a full call, the
    month's less a day of fresh windows for each day left in it (the instant's included) and a
    full call."""
    days_left = (capped_until(CapLimit.MONTHLY, at).date() - at.astimezone().date()).days
    return SpendCap(
        cap.daily_usd - reserve.fresh_daily_usd - reserve.call_usd,
        cap.monthly_usd - reserve.fresh_daily_usd * days_left - reserve.call_usd,
    )


def token_estimate(conn: sqlite3.Connection, tokens: int, now: datetime) -> float:
    """What a call using that many tokens should cost: the mean cost per token over the last
    week, else over all runs, or a cautious guess before any was used."""
    per_token = cost_per_token(conn, now - ESTIMATE_LOOKBACK)
    if per_token is None:
        per_token = cost_per_token(conn, None)
    return tokens * (UNMEASURED_COST_PER_TOKEN_USD if per_token is None else per_token)


def limit_reached(cap: SpendCap, spent: Spend, estimate: float) -> CapLimit | None:
    """The limit the call would cross, the monthly one first since it lasts longer."""
    if spent.month_usd + estimate > cap.monthly_usd:
        return CapLimit.MONTHLY
    if spent.today_usd + estimate > cap.daily_usd:
        return CapLimit.DAILY
    return None


def period_start(limit: CapLimit, at: datetime) -> datetime:
    """The local midnight starting the instant's day, or its calendar month."""
    day = at.astimezone().date()
    return _local_midnight(day if limit is CapLimit.DAILY else day.replace(day=1))


def capped_until(limit: CapLimit, at: datetime) -> datetime:
    """The local midnight ending the instant's day, or its calendar month."""
    day = at.astimezone().date()
    if limit is CapLimit.DAILY:
        return _local_midnight(day + timedelta(days=1))
    return _local_midnight((day.replace(day=1) + timedelta(days=32)).replace(day=1))


def first_cap_of_period(conn: sqlite3.Connection, limit: CapLimit, at: datetime) -> bool:
    """Whether no run started in the instant's day or month has yet stopped at this limit."""
    return not capped_runs_since(conn, period_start(limit, at), limit)


def current_cap(conn: sqlite3.Connection, cap: SpendCap, now: datetime) -> Capped | None:
    """The limit a full call would cross now, and when it resets, or None."""
    return cap_reached(conn, cap, now, call_estimate(conn, MAX_BATCH_WINDOWS, now))


def cap_reached(
    conn: sqlite3.Connection, cap: SpendCap, now: datetime, estimate: float
) -> Capped | None:
    """The limit a call of the estimated cost would cross now, and when it resets, or None."""
    limit = limit_reached(cap, spend(conn, now), estimate)
    return None if limit is None else Capped(limit, capped_until(limit, now))


def _local_midnight(day: date) -> datetime:
    return datetime.combine(day, time()).astimezone()
