from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from computer_history.classify.client import ModelClient
from computer_history.classify.run import FailedAfterStart, RunReport, classify_once
from computer_history.classify.spend import SpendCap
from computer_history.classify.startup import StartupGate
from computer_history.classify.windows import SourceHealth
from computer_history.failures import LIBRARY_FAILURES, named
from computer_history.host import Host
from computer_history.logs import fields
from computer_history.sources import FailureStreak, HealthFile, StreakAlert, StreakSubject
from computer_history.store.classification import CallCounts, recent_runs, run_call_counts

CLASSIFY_HEALTH_FILE_NAME = "classify-health.json"
FAILED_RUNS_BEFORE_ALERT = 3
CLASSIFY_STREAK = StreakSubject(
    "classification", "runs", FAILED_RUNS_BEFORE_ALERT, repeat=timedelta(days=1)
)
NO_CALL_ANSWERED = "no model call brought back a reply"

log = logging.getLogger(__name__)


def classify_health_file(db_path: Path) -> HealthFile:
    return HealthFile.beside(db_path, CLASSIFY_HEALTH_FILE_NAME)


def classify_streak(db_path: Path, notify: Callable[[StreakAlert], None]) -> FailureStreak:
    """The classification runs' failure streak, kept in its own file beside the database."""
    return FailureStreak(classify_health_file(db_path), notify=notify, subject=CLASSIFY_STREAK)


def classify_counted(
    conn: sqlite3.Connection,
    client: ModelClient,
    host: Host,
    streak: FailureStreak,
    *,
    now: datetime,
    health: SourceHealth,
    horizon: timedelta,
    cap: SpendCap,
    text_budget: int,
) -> RunReport | StartupGate | None:
    """Run classify_once and count it on the failure streak. A run that times out or can't reach
    OpenRouter in the first minutes after a start or wake never counts as failed, only as a
    success if a call answered."""
    newest = recent_runs(conn, 1)
    before = newest[0].id if newest else 0
    try:
        report = classify_once(
            conn,
            client,
            host,
            now=now,
            health=health,
            horizon=horizon,
            cap=cap,
            text_budget=text_budget,
        )
    except FailedAfterStart:
        _count_safely(partial(_count_answer, conn, streak, before, now))
        raise
    except Exception as exc:
        _count_safely(partial(_count, conn, streak, before, now, named(exc)))
        raise
    _count_safely(partial(_count, conn, streak, before, now, None))
    return report


def _count_safely(count: Callable[[], None]) -> None:
    """Count the run, logging a run it could not count rather than raising over the run's own
    outcome."""
    try:
        count()
    except LIBRARY_FAILURES as exc:
        log.warning("classification run not counted", extra=fields(error=named(exc)))


def _count(
    conn: sqlite3.Connection,
    streak: FailureStreak,
    before: int,
    now: datetime,
    error: str | None,
) -> None:
    counts = _new_call_counts(conn, before, now)
    if any(c.answered for c in counts):
        streak.succeeded(now)
    elif error is not None or counts:
        streak.failed(now, error or NO_CALL_ANSWERED)


def _count_answer(
    conn: sqlite3.Connection, streak: FailureStreak, before: int, now: datetime
) -> None:
    if any(c.answered for c in _new_call_counts(conn, before, now)):
        streak.succeeded(now)


def _new_call_counts(conn: sqlite3.Connection, before: int, now: datetime) -> list[CallCounts]:
    return [c for run_id, c in run_call_counts(conn, now).items() if run_id > before]
