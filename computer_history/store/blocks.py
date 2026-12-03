"""Blocks, assembled from the window labels on the ledger and rebuilt, never edited in place,
in the same transaction that writes the labels, around corrected blocks they never touch."""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from computer_history.store.db import transaction
from computer_history.store.ledger import (
    CLASSIFICATION_WINDOW,
    DecidedWindow,
    LedgerRow,
    WindowLabel,
    WindowOutcome,
    add_attempts,
    delete_windows,
    insert_windows,
    ledger_rows,
)
from computer_history.store.timefmt import to_utc, utc_iso

MAX_BLOCK_TAGS = 8


class BlockStatus(Enum):
    AUTO = "auto"
    CORRECTED = "corrected"


@dataclass(frozen=True)
class AssembledBlock:
    started_at: datetime
    ended_at: datetime
    project_id: int | None
    work_type_id: int | None
    confidence: float
    summary: str
    tags: tuple[str, ...]


@dataclass(frozen=True)
class StoredBlock:
    """A block with its project and work type by name, None for Unassigned or no work type."""

    id: int
    started_at: datetime
    ended_at: datetime
    project: str | None
    work_type: str | None
    confidence: float | None
    summary: str | None
    tags: tuple[str, ...]
    status: BlockStatus


@dataclass(frozen=True)
class RecordedWindows:
    """The windows whose ledger rows were written, and how many blocks were rebuilt."""

    written: tuple[DecidedWindow, ...]
    blocks: int


def record_windows(
    conn: sqlite3.Connection,
    run_id: int,
    windows: Sequence[DecidedWindow],
    *,
    now: datetime,
    replacing: Collection[datetime] = (),
) -> RecordedWindows:
    """Write the windows' ledger rows, replacing the rows of those taken again unless the redo
    failed, and rebuild the uncorrected blocks around them in one transaction."""
    if not windows:
        return RecordedWindows((), 0)
    with transaction(conn):
        redone = [window for window in windows if window.start in replacing]
        delete_windows(conn, [w.start for w in redone if w.outcome is not WindowOutcome.FAILED])
        add_attempts(conn, [w.start for w in redone if w.outcome is WindowOutcome.FAILED])
        written = tuple(insert_windows(conn, run_id, windows))
        if not written:
            return RecordedWindows((), 0)
        start = min(window.start for window in written)
        end = max(window.start for window in written) + CLASSIFICATION_WINDOW
        return RecordedWindows(written, _rebuild_blocks(conn, start, end, now))


_INSERT_AUTO_BLOCK = """
INSERT INTO blocks
  (started_at, ended_at, project_id, work_type_id, confidence, status, summary, created_at,
   updated_at)
SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?
WHERE NOT EXISTS (
  SELECT 1 FROM blocks WHERE status = ? AND started_at < ? AND ended_at > ?
)
"""


def _rebuild_blocks(conn: sqlite3.Connection, start: datetime, end: datetime, now: datetime) -> int:
    """Delete the uncorrected blocks touching the span and assemble them again from the ledger
    rows outside corrected time."""
    lowest, highest = conn.execute(
        "SELECT MIN(started_at), MAX(ended_at) FROM blocks"
        " WHERE status = ? AND started_at <= ? AND ended_at >= ?",
        (BlockStatus.AUTO.value, utc_iso(end), utc_iso(start)),
    ).fetchone()
    if lowest is not None:
        start, end = min(start, to_utc(lowest)), max(end, to_utc(highest))
    conn.execute(
        "DELETE FROM blocks WHERE status = ? AND started_at < ? AND ended_at > ?",
        (BlockStatus.AUTO.value, utc_iso(end), utc_iso(start)),
    )
    walls = _corrected_spans(conn, start, end)
    rows = [
        row for row in ledger_rows(conn, start, end) if not _in_corrected_time(row.start, walls)
    ]
    stamp = utc_iso(now)
    written = 0
    for block in assemble_blocks(rows):
        started, ended = utc_iso(block.started_at), utc_iso(block.ended_at)
        cursor = conn.execute(
            _INSERT_AUTO_BLOCK,
            (
                started,
                ended,
                block.project_id,
                block.work_type_id,
                block.confidence,
                BlockStatus.AUTO.value,
                block.summary,
                stamp,
                stamp,
                BlockStatus.CORRECTED.value,
                ended,
                started,
            ),
        )
        if not cursor.rowcount:
            continue
        conn.executemany(
            "INSERT INTO block_tags (block_id, tag) VALUES (?, ?)",
            ((cursor.lastrowid, tag) for tag in block.tags),
        )
        written += 1
    return written


def _corrected_spans(
    conn: sqlite3.Connection, start: datetime, end: datetime
) -> list[tuple[datetime, datetime]]:
    rows = conn.execute(
        "SELECT started_at, ended_at FROM blocks"
        " WHERE status = ? AND started_at < ? AND ended_at > ?",
        (BlockStatus.CORRECTED.value, utc_iso(end + CLASSIFICATION_WINDOW), utc_iso(start)),
    )
    return [(to_utc(started), to_utc(ended)) for started, ended in rows]


def _in_corrected_time(window_start: datetime, walls: Sequence[tuple[datetime, datetime]]) -> bool:
    window_end = window_start + CLASSIFICATION_WINDOW
    return any(started < window_end and ended > window_start for started, ended in walls)


def assemble_blocks(rows: Sequence[LedgerRow]) -> list[AssembledBlock]:
    """Consecutive labelled windows with the same project and work type, one block per run of
    them."""
    runs: list[list[LedgerRow]] = []
    for row in rows:
        previous = runs[-1][-1] if runs else None
        if row.label is None:
            continue
        if (
            previous is not None
            and previous.label is not None
            and previous.start + CLASSIFICATION_WINDOW == row.start
            and _same_labels(previous.label, row.label)
        ):
            runs[-1].append(row)
        else:
            runs.append([row])
    return [_merged(run) for run in runs]


def _same_labels(a: WindowLabel, b: WindowLabel) -> bool:
    return (a.project_id, a.work_type_id) == (b.project_id, b.work_type_id)


def _merged(run: Sequence[LedgerRow]) -> AssembledBlock:
    labels = [row.label for row in run if row.label is not None]
    first = labels[0]
    best = max(enumerate(labels), key=lambda pair: (pair[1].confidence, -pair[0]))[1]
    counts = Counter(tag for label in labels for tag in label.tags)
    order: dict[str, int] = {}
    for label in labels:
        for tag in label.tags:
            order.setdefault(tag, len(order))
    tags = sorted(counts, key=lambda tag: (-counts[tag], order[tag]))[:MAX_BLOCK_TAGS]
    return AssembledBlock(
        run[0].start,
        run[-1].start + CLASSIFICATION_WINDOW,
        first.project_id,
        first.work_type_id,
        sum(label.confidence for label in labels) / len(labels),
        best.summary,
        tuple(tags),
    )


def blocks_between(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[StoredBlock]:
    """The blocks overlapping the span, oldest first, with their tags."""
    rows = conn.execute(
        "SELECT b.id, b.started_at, b.ended_at, p.name, w.name, b.confidence, b.summary,"
        " b.status, (SELECT json_group_array(tag) FROM"
        " (SELECT tag FROM block_tags WHERE block_id = b.id ORDER BY rowid))"
        " FROM blocks AS b"
        " LEFT JOIN projects AS p ON p.id = b.project_id"
        " LEFT JOIN work_types AS w ON w.id = b.work_type_id"
        " WHERE b.started_at < ? AND b.ended_at > ? ORDER BY b.started_at",
        (utc_iso(end), utc_iso(start)),
    )
    return [
        StoredBlock(
            block_id,
            to_utc(started),
            to_utc(ended),
            project,
            work_type,
            confidence,
            summary,
            tuple(_json_list(tags)),
            BlockStatus(status),
        )
        for block_id, started, ended, project, work_type, confidence, summary, status, tags in rows
    ]


def _json_list(text: str | None) -> list[str]:
    found: list[object] = json.loads(text) if text else []
    return [str(item) for item in found]
