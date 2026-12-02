"""The single write path for raw data: observations, their signals, ingest progress."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import NamedTuple

from computer_history.store.db import transaction
from computer_history.store.progress import ProgressUpdate, write_with_batch
from computer_history.store.signals import (
    Projector,
    SignalRow,
    stamp_projection_if_no_signals,
    write_signals,
)
from computer_history.store.timefmt import to_utc, utc_iso


@dataclass(frozen=True)
class Observation:
    """One raw source event. payload is the source's JSON, stored verbatim."""

    source: str
    source_id: str
    started_at: datetime | str
    ended_at: datetime | str
    payload: str


class InsertResult(NamedTuple):
    inserted: int
    skipped: int
    progress_moved: bool = False


_INSERT_OBSERVATION = """
INSERT INTO observations (source, source_id, started_at, ended_at, payload, ingested_at)
VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT (source, source_id) DO NOTHING
"""

_RECORD_LONGEST = """
INSERT INTO observation_lengths (source, longest_seconds) VALUES (?, ?)
ON CONFLICT (source) DO UPDATE SET longest_seconds = excluded.longest_seconds
WHERE longest_seconds < excluded.longest_seconds
"""


def insert_observations(
    conn: sqlite3.Connection,
    observations: Iterable[Observation],
    *,
    project: Projector,
    progress: ProgressUpdate | None = None,
    now: datetime | None = None,
    projection: int | None = None,
) -> InsertResult:
    """Atomically write a batch of observations, their signals and optionally the source's
    progress, recording the projection version when no older signal is stored.
    """
    if conn.in_transaction:
        raise RuntimeError(
            "insert_observations opens its own transaction; "
            "it must not be called inside transaction()"
        )
    rows = [_prepare(observation) for observation in observations]
    ingested_at = utc_iso(datetime.now(UTC) if now is None else now)
    inserted = 0
    signals: list[SignalRow] = []
    longest: dict[str, int] = {}
    with transaction(conn):
        for source, source_id, started, ended, payload in rows:
            result = conn.execute(
                _INSERT_OBSERVATION, (source, source_id, started, ended, payload, ingested_at)
            )
            if result.rowcount == 0:
                continue
            inserted += 1
            longest[source] = max(longest.get(source, 0), _whole_seconds(started, ended))
            observation_id = result.lastrowid
            assert observation_id is not None, "an inserted row has a rowid"
            signal = project(source, payload)
            if signal is not None:
                signals.append((observation_id, source, started, ended, signal))
        if projection is not None and signals:
            stamp_projection_if_no_signals(conn, projection)
        write_signals(conn, signals)
        conn.executemany(_RECORD_LONGEST, longest.items())
        moved = progress is not None and write_with_batch(conn, progress, advanced_at=ingested_at)
    return InsertResult(inserted=inserted, skipped=len(rows) - inserted, progress_moved=moved)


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


def _whole_seconds(started: str, ended: str) -> int:
    """An upper bound on the observation's length, in whole seconds."""
    whole = to_utc(ended).replace(microsecond=0) - to_utc(started).replace(microsecond=0)
    return whole // timedelta(seconds=1) + 1


def _prepare(observation: Observation) -> tuple[str, str, str, str, str]:
    if not observation.source:
        raise ValueError(f"observation {observation.source_id!r} has no source")
    if not observation.source_id:
        raise ValueError(f"observation from {observation.source!r} has no source_id")
    started = utc_iso(observation.started_at)
    ended = utc_iso(observation.ended_at)
    if ended < started:
        raise ValueError(
            f"observation {observation.source}/{observation.source_id} ends before it starts"
        )
    return observation.source, observation.source_id, started, ended, observation.payload
