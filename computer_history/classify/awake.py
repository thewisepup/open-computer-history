from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from computer_history.sources.capture_spool import (
    RecordKind,
    StoredRecord,
    newest_stored,
    stored_records,
)

_TICK = timedelta(microseconds=1)


def awake_for(
    conn: sqlite3.Connection,
    start: datetime,
    end: datetime,
    span: timedelta,
    woke_by: datetime | None,
) -> bool:
    """Whether the Mac was awake for at least the span between start and end: asleep from each
    stored slept record until the next record, or until the instant it was known awake again."""
    if end - start < span:
        return False
    sleeps = _Sleeps(start, end, woke_by)
    top = end
    while top > start:
        bottom = max(start, top - span)
        records = stored_records(conn, bottom, top)
        for record in reversed(records):
            if record.at < top or top == end:
                sleeps.add(record)
        if sleeps.settled_awake >= span:
            return True
        if sleeps.asleep > end - start - span:
            return False
        top = bottom
    before = newest_stored(conn, until=start - _TICK)
    if before is not None:
        sleeps.add(StoredRecord(*before))
    return end - start - sleeps.asleep >= span


class _Sleeps:
    """Asleep time inside a range, from records added newest first."""

    def __init__(self, start: datetime, end: datetime, woke_by: datetime | None) -> None:
        self._start, self._end, self._woke_by = start, end, woke_by
        self._after: datetime | None = None
        self.asleep = timedelta()

    @property
    def settled_awake(self) -> timedelta:
        """Awake time after the oldest record added, which no older record can change."""
        return self._end - (self._after or self._end) - self.asleep

    def add(self, record: StoredRecord) -> None:
        if record.kind == RecordKind.SLEPT:
            until = self._after
            if until is None:
                woke = self._woke_by
                until = woke if woke is not None and woke > record.at else self._end
            overlap = min(until, self._end) - max(record.at, self._start)
            self.asleep += max(overlap, timedelta())
        self._after = record.at
