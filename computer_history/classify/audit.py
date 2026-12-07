from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import cast

from computer_history.classify.client import (
    MODEL,
    Message,
    ModelRequest,
    Role,
    Usage,
    wire_messages,
)
from computer_history.classify.digest import DIGEST_VERSION
from computer_history.store.classification import (
    CallCounts,
    ClassificationCall,
    RunRecord,
    StoredCall,
    WindowOutcome,
    WindowRecord,
    grid_floor,
    insert_call,
    prune_calls,
    recent_runs,
    run_call_counts,
    run_record,
    window_calls,
    window_record,
)

CALL_RETENTION = timedelta(days=30)


def prune_expired_calls(conn: sqlite3.Connection, now: datetime) -> int:
    """Delete the calls past the call retention and return how many."""
    return prune_calls(conn, now - CALL_RETENTION)


def stored_prompt(request: ModelRequest) -> str:
    """The request's messages as its call row keeps them: JSON, exactly as they were sent."""
    return json.dumps(wire_messages(request.messages))


def record_call(
    conn: sqlite3.Connection,
    run_id: int,
    window_starts: Sequence[datetime],
    prompt: str,
    reply: str | None,
    usage: Usage | None,
    errors: Sequence[str],
    latency_ms: int,
    now: datetime,
) -> int:
    """Write one model call's row in the call audit and return its id."""
    return insert_call(
        conn,
        ClassificationCall(
            run_id,
            tuple(window_starts),
            prompt,
            reply,
            tuple(errors),
            None if usage is None else usage.prompt_tokens,
            None if usage is None else usage.completion_tokens,
            None if usage is None else usage.cost,
            latency_ms,
            MODEL,
            DIGEST_VERSION,
            now,
        ),
    )


def prompt_messages(prompt: str) -> list[Message]:
    """The messages a call row's prompt holds."""
    found = cast(list[dict[str, str]], json.loads(prompt))
    return [Message(Role(message["role"]), message["content"]) for message in found]


@dataclass(frozen=True)
class WindowAudit:
    """Why a classification window has its outcome: its ledger row, the run that decided it,
    and every kept call that asked about it."""

    start: datetime
    record: WindowRecord | None
    run: RunRecord | None
    calls: list[StoredCall]


def inspect_window(conn: sqlite3.Connection, at: datetime) -> WindowAudit:
    """The audit of the classification window holding the instant."""
    start = grid_floor(at)
    record = window_record(conn, start)
    run = None if record is None else run_record(conn, record.run_id)
    return WindowAudit(start, record, run, window_calls(conn, start))


@dataclass(frozen=True)
class RunAudit:
    """A run with its kept calls counted, None once they are past the call retention."""

    run: RunRecord
    calls: CallCounts | None


def recent_run_audits(conn: sqlite3.Connection, limit: int, *, now: datetime) -> list[RunAudit]:
    """The most recent runs, newest first, each with its calls counted."""
    runs = recent_runs(conn, limit)
    if not runs:
        return []
    counts = run_call_counts(conn, min(run.started_at for run in runs))
    kept_since = now - CALL_RETENTION
    return [
        RunAudit(
            run,
            counts.get(
                run.id,
                None if run.started_at < kept_since and _made_calls(run) else CallCounts(0, 0, 0),
            ),
        )
        for run in runs
    ]


def _made_calls(run: RunRecord) -> bool:
    """Whether the run's own row shows it called the model: a window labelled or failed, tokens
    used, or an error that ended it."""
    windows = run.totals.windows
    return bool(
        windows.get(WindowOutcome.LABELLED)
        or windows.get(WindowOutcome.FAILED)
        or run.totals.input_tokens
        or run.error
    )
