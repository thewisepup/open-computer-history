"""The call audit: one classification_calls row per model call, with its exact prompt and raw
reply."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime

from computer_history.store.timefmt import to_utc, utc_iso


@dataclass(frozen=True)
class ClassificationCall:
    """One model call: the windows it asked about, its prompt and reply, what failed, and what it
    cost."""

    run_id: int
    window_starts: tuple[datetime, ...]
    prompt: str
    reply: str | None
    errors: tuple[str, ...]
    input_tokens: int | None
    output_tokens: int | None
    cost: float | None
    latency_ms: int
    model: str
    digest_version: int
    created_at: datetime


@dataclass(frozen=True)
class StoredCall:
    id: int
    call: ClassificationCall


_COLUMNS = (
    "run_id, window_starts, prompt, reply, validation_errors, input_tokens, output_tokens, cost,"
    " latency_ms, model, digest_version, created_at"
)
_PLACEHOLDERS = ", ".join("?" for _ in _COLUMNS.split(","))


def insert_call(conn: sqlite3.Connection, call: ClassificationCall) -> int:
    """Record the call and return its id."""
    cursor = conn.execute(
        f"INSERT INTO classification_calls ({_COLUMNS}) VALUES ({_PLACEHOLDERS})",
        (
            call.run_id,
            json.dumps([utc_iso(start) for start in call.window_starts]),
            call.prompt,
            call.reply,
            json.dumps(list(call.errors)) if call.errors else None,
            call.input_tokens,
            call.output_tokens,
            call.cost,
            call.latency_ms,
            call.model,
            call.digest_version,
            utc_iso(call.created_at),
        ),
    )
    call_id = cursor.lastrowid
    if call_id is None:
        raise RuntimeError("classification_calls insert returned no id")
    return call_id


def prune_calls(conn: sqlite3.Connection, before: datetime) -> int:
    """Delete the calls made before the instant and return how many."""
    cursor = conn.execute(
        "DELETE FROM classification_calls WHERE created_at < ?", (utc_iso(before),)
    )
    return cursor.rowcount


def window_calls(conn: sqlite3.Connection, window_start: datetime) -> list[StoredCall]:
    """The kept calls that asked about the classification window, oldest first."""
    start = utc_iso(window_start)
    rows = conn.execute(
        f"SELECT id, {_COLUMNS} FROM classification_calls"
        " WHERE created_at >= ?"
        " AND EXISTS (SELECT 1 FROM json_each(window_starts) WHERE value = ?)"
        " ORDER BY id",
        (start, start),
    )
    return [_stored(*row) for row in rows]


@dataclass(frozen=True)
class CallCounts:
    calls: int
    failed: int
    answered: int


def run_call_counts(conn: sqlite3.Connection, since: datetime) -> dict[int, CallCounts]:
    """Each run's kept calls made at or after the instant, how many of them failed, and how many
    brought back a reply."""
    rows = conn.execute(
        "SELECT run_id, COUNT(*), COUNT(validation_errors), COUNT(reply)"
        " FROM classification_calls WHERE created_at >= ? GROUP BY run_id",
        (utc_iso(since),),
    )
    return {run_id: CallCounts(calls, failed, answered) for run_id, calls, failed, answered in rows}


def _stored(
    call_id: int,
    run_id: int,
    window_starts: str,
    prompt: str,
    reply: str | None,
    errors: str | None,
    input_tokens: int | None,
    output_tokens: int | None,
    cost: float | None,
    latency_ms: int | None,
    model: str,
    digest_version: int,
    created_at: str,
) -> StoredCall:
    return StoredCall(
        call_id,
        ClassificationCall(
            run_id,
            tuple(to_utc(start) for start in json.loads(window_starts)),
            prompt,
            reply,
            tuple(json.loads(errors)) if errors else (),
            input_tokens,
            output_tokens,
            cost,
            latency_ms or 0,
            model,
            digest_version,
            to_utc(created_at),
        ),
    )
