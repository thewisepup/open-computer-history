"""Ingest health: the watch loop's failure streak, counted once per cycle in `ingest-health.json`
beside the database."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from computer_history.host import ALERT_REPEAT
from computer_history.sources.commit import FailureKind
from computer_history.sources.failure_streak import (
    FailureStreak,
    HealthFile,
    Recovery,
    StreakAlert,
    StreakSubject,
)
from computer_history.sources.runner import CycleSummary

__all__ = [
    "ALERT_AFTER_FAILURES",
    "INGEST_STREAK",
    "count_cycle",
    "ingest_health_file",
    "ingest_streak",
]

HEALTH_FILE_NAME = "ingest-health.json"
ALERT_AFTER_FAILURES = 5
INGEST_STREAK = StreakSubject("ingest", "cycles", ALERT_AFTER_FAILURES, ALERT_REPEAT)


def ingest_health_file(db_path: Path) -> HealthFile:
    return HealthFile.beside(db_path, HEALTH_FILE_NAME)


def ingest_streak(db_path: Path, notify: Callable[[StreakAlert], None] | None) -> FailureStreak:
    """The watch loop's failure streak, carried on from the ingest health beside the database."""
    return FailureStreak(ingest_health_file(db_path), INGEST_STREAK, notify=notify)


def count_cycle(streak: FailureStreak, summary: CycleSummary) -> Recovery | None:
    """Count one cycle: ok when every stream committed, else failed with each stream's error,
    its sources unavailable when every failure was one."""
    if summary.ok:
        return streak.succeeded(summary.at)
    streak.failed(
        summary.at,
        "; ".join(f"{f.stream}: {f.error}" if f.stream else f.error for f in summary.failures),
        sources_unavailable=all(f.kind is FailureKind.SOURCE for f in summary.failures),
    )
    return None
