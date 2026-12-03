from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from computer_history.classify.client import ModelClient
from computer_history.classify.run import RunReport, classify_once
from computer_history.classify.windows import SourceHealth
from computer_history.failures import named
from computer_history.sources import FailureStreak, HealthFile, StreakAlert, StreakSubject
from computer_history.store import recent_runs, run_call_counts

CLASSIFY_HEALTH_FILE_NAME = "classify-health.json"
FAILED_RUNS_BEFORE_ALERT = 3
CLASSIFY_STREAK = StreakSubject(
    "classification", "runs", FAILED_RUNS_BEFORE_ALERT, repeat=timedelta(days=1)
)
NO_CALL_ANSWERED = "no model call brought back a reply"


def classify_health_file(db_path: Path) -> HealthFile:
    return HealthFile(db_path.parent / CLASSIFY_HEALTH_FILE_NAME)


def classify_streak(db_path: Path, notify: Callable[[StreakAlert], None]) -> FailureStreak:
    """The classification runs' failure streak, kept in its own file beside the database."""
    return FailureStreak(classify_health_file(db_path), notify=notify, subject=CLASSIFY_STREAK)


def classify_counted(
    conn: sqlite3.Connection,
    client: ModelClient,
    streak: FailureStreak,
    *,
    now: datetime,
    health: SourceHealth,
) -> RunReport | None:
    """Run classify_once and count it on the streak: ok once a model call brought back a reply,
    failed when none did and the run raised or made calls, not counted otherwise."""
    newest = recent_runs(conn, 1)
    before = newest[0].id if newest else 0
    try:
        report = classify_once(conn, client, now=now, health=health)
    except Exception as exc:
        _count(conn, streak, before, now, named(exc))
        raise
    _count(conn, streak, before, now, None)
    return report


def _count(
    conn: sqlite3.Connection,
    streak: FailureStreak,
    before: int,
    now: datetime,
    error: str | None,
) -> None:
    counts = [c for run_id, c in run_call_counts(conn, now).items() if run_id > before]
    if any(c.answered for c in counts):
        streak.succeeded(now)
    elif error is not None or counts:
        streak.failed(now, error or NO_CALL_ANSWERED)
