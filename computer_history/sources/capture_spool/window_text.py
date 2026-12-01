from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import NamedTuple

from computer_history.sources.capture_spool.record import (
    CAPTURE_KIND,
    EXCLUDED_KIND,
    SLEPT_KIND,
    WINDOW_TEXT_SOURCE,
    WOKE_KIND,
)
from computer_history.store import latest_payload_value, payload_values
from computer_history.text import clean_text

KIND_PATH = "$.kind"
APP_PATH = "$.app_name"
FLAG_PATHS = ("$.text_cut_off", "$.timed_out")


class StoredRecord(NamedTuple):
    at: datetime
    kind: str | None
    cut_off: bool = False
    timed_out: bool = False
    app: str | None = None


@dataclass(frozen=True)
class DayCounts:
    captures: int = 0
    excluded: int = 0
    cut_off: int = 0
    timed_out: int = 0
    slept: int = 0
    woke: int = 0


def stored_records(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[StoredRecord]:
    """The stored records captured in the range, oldest first."""
    rows = payload_values(conn, WINDOW_TEXT_SOURCE, start, end, (KIND_PATH, *FLAG_PATHS, APP_PATH))
    return [
        StoredRecord(
            row.started_at,
            kind if isinstance(kind, str) else None,
            bool(cut),
            bool(out),
            clean_text(app),
        )
        for row in rows
        for kind, cut, out, app in [row.values]
    ]


def newest_stored(
    conn: sqlite3.Connection, *, until: datetime, kind: str | None = None
) -> tuple[datetime, str | None] | None:
    found = latest_payload_value(conn, WINDOW_TEXT_SOURCE, KIND_PATH, until=until, matching=kind)
    if found is None:
        return None
    at, value = found
    return at, value if isinstance(value, str) else None


def day_counts(records: Iterable[StoredRecord], since: datetime) -> DayCounts:
    captures = excluded = cut_off = timed_out = slept = woke = 0
    for record in records:
        if record.at < since:
            continue
        if record.kind == EXCLUDED_KIND:
            excluded += 1
        elif record.kind == SLEPT_KIND:
            slept += 1
        elif record.kind == WOKE_KIND:
            woke += 1
        elif record.kind == CAPTURE_KIND:
            captures += 1
            cut_off += record.cut_off
            timed_out += record.timed_out
    return DayCounts(captures, excluded, cut_off, timed_out, slept, woke)
