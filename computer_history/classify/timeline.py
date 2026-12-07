from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from computer_history.store.classification import (
    CLASSIFICATION_WINDOW,
    LedgerRow,
    WindowOutcome,
    blocks_between,
    ledger_rows,
)

UNASSIGNED = "Unassigned"


@dataclass(frozen=True)
class TimelineEntry:
    """A block, as labelled time, or a stretch of windows with one other outcome, with the part
    of it inside the day."""

    outcome: WindowOutcome
    started_at: datetime
    ended_at: datetime
    day_start: datetime
    day_end: datetime
    project: str | None = None
    work_type: str | None = None
    summary: str | None = None
    tags: tuple[str, ...] = ()

    @property
    def seconds_in_day(self) -> float:
        return (self.day_end - self.day_start).total_seconds()


@dataclass(frozen=True)
class DayTimeline:
    """One local day's blocks and its AFK, unobserved and other unlabelled stretches."""

    day: date
    start: datetime
    end: datetime
    entries: tuple[TimelineEntry, ...]

    @property
    def totals(self) -> Counter[WindowOutcome]:
        """Seconds of the day per outcome, counting only the part of each entry inside it."""
        totals: Counter[WindowOutcome] = Counter()
        for entry in self.entries:
            totals[entry.outcome] += round(entry.seconds_in_day)
        return totals


def day_timeline(conn: sqlite3.Connection, day: date) -> DayTimeline:
    """The local day's blocks and unlabelled stretches, oldest first."""
    start = datetime.combine(day, time()).astimezone()
    end = datetime.combine(day + timedelta(days=1), time()).astimezone()
    entries = [
        TimelineEntry(
            WindowOutcome.LABELLED,
            block.started_at,
            block.ended_at,
            *_inside(block.started_at, block.ended_at, start, end),
            block.project,
            block.work_type,
            block.summary,
            block.tags,
        )
        for block in blocks_between(conn, start, end)
    ]
    entries += [
        TimelineEntry(outcome, first, last, *_inside(first, last, start, end))
        for outcome, first, last in _stretches(ledger_rows(conn, start, end))
    ]
    return DayTimeline(day, start, end, tuple(sorted(entries, key=lambda e: e.started_at)))


def _stretches(rows: Sequence[LedgerRow]) -> list[tuple[WindowOutcome, datetime, datetime]]:
    """Runs of adjacent unlabelled windows with the same outcome."""
    found: list[tuple[WindowOutcome, datetime, datetime]] = []
    for row in rows:
        if row.outcome is WindowOutcome.LABELLED:
            continue
        end = row.start + CLASSIFICATION_WINDOW
        if found and found[-1][0] is row.outcome and found[-1][2] == row.start:
            found[-1] = (row.outcome, found[-1][1], end)
        else:
            found.append((row.outcome, row.start, end))
    return found


def _inside(
    first: datetime, last: datetime, start: datetime, end: datetime
) -> tuple[datetime, datetime]:
    """The part of the entry inside the day."""
    return max(first, start), min(last, end)
