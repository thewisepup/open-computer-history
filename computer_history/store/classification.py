"""What a classification run reads: signals over a span, where a source's history begins, and
the projects and work types the model may choose from."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from computer_history.store.status import EARLIEST_START
from computer_history.store.timefmt import to_utc, utc_iso


@dataclass(frozen=True)
class SignalSpan:
    """One signal's source, time and the fields a digest shows."""

    source: str
    started_at: datetime
    ended_at: datetime
    app: str | None
    domain: str | None
    title: str | None


@dataclass(frozen=True)
class ListedProject:
    id: int
    name: str
    description: str | None


@dataclass(frozen=True)
class ActiveWorkType:
    id: int
    name: str
    definition: str


def signals_between(
    conn: sqlite3.Connection, sources: Iterable[str], start: datetime, end: datetime
) -> list[SignalSpan]:
    """The signals of the sources that overlap the span, oldest first."""
    start_text, end_text = utc_iso(start), utc_iso(end)
    found: list[SignalSpan] = []
    for source in sources:
        rows = conn.execute(
            "SELECT started_at, ended_at, app, domain, title FROM signals "
            f"WHERE source = ? AND started_at >= {EARLIEST_START} AND started_at < ? "
            "AND ended_at > ?",
            (source, start_text, source, end_text, start_text),
        )
        found += [
            SignalSpan(source, to_utc(a), to_utc(b), app, domain, title)
            for a, b, app, domain, title in rows
        ]
    return sorted(found, key=lambda span: (span.started_at, span.source))


def first_observation_at(conn: sqlite3.Connection, sources: Iterable[str]) -> datetime | None:
    """When the earliest stored observation of any of the sources starts."""
    starts = [
        row[0]
        for source in sources
        for row in conn.execute(
            "SELECT MIN(started_at) FROM observations WHERE source = ?", (source,)
        )
        if row[0] is not None
    ]
    return to_utc(min(starts)) if starts else None


def listed_projects(conn: sqlite3.Connection) -> list[ListedProject]:
    """The projects a window may be labelled with: neither archived nor merged, by name."""
    rows = conn.execute(
        "SELECT id, name, description FROM projects "
        "WHERE status IN ('proposed', 'confirmed') AND merged_into_id IS NULL ORDER BY match_key"
    )
    return [ListedProject(*row) for row in rows]


def active_work_types(conn: sqlite3.Connection) -> list[ActiveWorkType]:
    rows = conn.execute(
        "SELECT id, name, definition FROM work_types "
        "WHERE status = 'active' AND merged_into_id IS NULL ORDER BY match_key"
    )
    return [ActiveWorkType(*row) for row in rows]
