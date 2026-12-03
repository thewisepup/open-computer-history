from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from enum import Enum

from computer_history.store import (
    RunStatus,
    cost_per_sent_window,
    recent_runs,
    run_cost_since,
    runs_ended_since,
)

ESTIMATE_LOOKBACK = timedelta(days=7)
UNMEASURED_COST_PER_WINDOW_USD = 0.01


class CapLimit(Enum):
    DAILY = "daily"
    MONTHLY = "monthly"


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
class Capped:
    limit: CapLimit
    until: datetime


def spend(conn: sqlite3.Connection, now: datetime) -> Spend:
    return Spend(
        run_cost_since(conn, period_start(CapLimit.DAILY, now)),
        run_cost_since(conn, period_start(CapLimit.MONTHLY, now)),
    )


def call_estimate(conn: sqlite3.Connection, windows: int, now: datetime) -> float:
    """What a call sending the windows should cost: the mean cost per window sent over the last
    week, else over all runs, or a cautious guess before any was sent."""
    per_window = cost_per_sent_window(conn, now - ESTIMATE_LOOKBACK)
    if per_window is None:
        per_window = cost_per_sent_window(conn, None)
    return windows * (UNMEASURED_COST_PER_WINDOW_USD if per_window is None else per_window)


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
    """Whether no run started in the instant's day or month has yet ended at this limit."""
    return not runs_ended_since(conn, period_start(limit, at), RunStatus.CAPPED, limit.value)


def current_cap(conn: sqlite3.Connection, now: datetime) -> Capped | None:
    """The limit the latest run stopped at, while its day or month lasts."""
    latest = recent_runs(conn, 1)
    if not latest or latest[0].status is not RunStatus.CAPPED or latest[0].error is None:
        return None
    run = latest[0]
    limit = CapLimit(run.error)
    until = capped_until(limit, run.started_at)
    return Capped(limit, until) if until > now else None


def _local_midnight(day: date) -> datetime:
    return datetime.combine(day, time()).astimezone()
