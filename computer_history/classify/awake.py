from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta

from computer_history.sources.capture_spool import SLEPT_KIND, WOKE_KIND, newest_stored

_TICK = timedelta(microseconds=1)


def awake_for(conn: sqlite3.Connection, start: datetime, end: datetime, span: timedelta) -> bool:
    """Whether the Mac was awake for at least the span between start and end, leaving out each
    stored sleep."""
    awake, edge = timedelta(), end
    for slept, woke in _sleeps(conn, end):
        if woke <= start:
            break
        awake += max(edge - max(woke, start), timedelta())
        edge = min(edge, slept)
        if awake >= span or edge <= start:
            return awake >= span
    return awake + max(edge - start, timedelta()) >= span


def _sleeps(conn: sqlite3.Connection, end: datetime) -> Iterator[tuple[datetime, datetime]]:
    """Each stored sleep before the instant, newest first, one whose woke record is not stored yet
    lasting until the instant."""
    slept = newest_stored(conn, until=end, kind=SLEPT_KIND)
    woke = newest_stored(conn, until=end, kind=WOKE_KIND)
    until = end
    if slept is not None and (woke is None or slept[0] > woke[0]):
        yield slept[0], end
        until = slept[0] - _TICK
    while (woke := newest_stored(conn, until=until, kind=WOKE_KIND)) is not None:
        slept = newest_stored(conn, until=woke[0], kind=SLEPT_KIND)
        if slept is None:
            return
        yield slept[0], woke[0]
        until = slept[0] - _TICK
