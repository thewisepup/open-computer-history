"""Blocks, assembled from the window labels on the ledger and rebuilt, never edited in place,
in the same transaction that writes the labels. A corrected block is locked: no rebuild changes,
overlaps or merges into it."""

from __future__ import annotations

import json
import logging
import sqlite3
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from computer_history.logs import fields
from computer_history.store.classification.ledger import (
    CLASSIFICATION_WINDOW,
    DecidedWindow,
    LedgerRow,
    WindowLabel,
    WindowOutcome,
    add_attempts,
    delete_windows,
    grid_floor,
    insert_windows,
    ledger_rows,
)
from computer_history.store.db import transaction
from computer_history.store.timefmt import to_utc, utc_iso

MAX_BLOCK_TAGS = 8

Span = tuple[datetime, datetime]

log = logging.getLogger(__name__)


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


class CorrectionOverlaps(ValueError):
    def __init__(self, start: datetime, end: datetime) -> None:
        super().__init__(
            f"a corrected block already holds part of {utc_iso(start)} to {utc_iso(end)}"
        )


def record_correction(
    conn: sqlite3.Connection,
    start: datetime,
    end: datetime,
    *,
    project_id: int | None,
    work_type_id: int | None,
    tags: Sequence[str],
    now: datetime,
) -> int:
    """Store a corrected block over the span and rebuild the uncorrected blocks it lands on in one
    transaction, returning its id; a span another corrected block overlaps is refused."""
    stamp = utc_iso(now)
    with transaction(conn):
        if _locked_spans(conn, start, end):
            raise CorrectionOverlaps(start, end)
        cursor = conn.execute(
            "INSERT INTO blocks (started_at, ended_at, project_id, work_type_id, status,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                utc_iso(start),
                utc_iso(end),
                project_id,
                work_type_id,
                BlockStatus.CORRECTED.value,
                stamp,
                stamp,
            ),
        )
        block_id = cursor.lastrowid
        if block_id is None:
            raise RuntimeError("blocks insert returned no id")
        conn.executemany(
            "INSERT INTO block_tags (block_id, tag) VALUES (?, ?)",
            ((block_id, tag) for tag in dict.fromkeys(tags)),
        )
        _rebuild_blocks(conn, start, end, now)
    return block_id


_INSERT_AUTO_BLOCK = """
INSERT INTO blocks
  (started_at, ended_at, project_id, work_type_id, confidence, status, summary, created_at,
   updated_at)
SELECT ?, ?, ?, ?, ?, ?, ?, ?, ?
WHERE NOT EXISTS (
  SELECT 1 FROM blocks WHERE status = ? AND started_at < ? AND ended_at > ?
)
"""

_AUTO_BOUNDS = "SELECT MIN(started_at), MAX(ended_at) FROM blocks WHERE status = ? AND "
_TOUCHING = _AUTO_BOUNDS + "started_at <= ? AND ended_at >= ?"
_OVERLAPPING = _AUTO_BOUNDS + "started_at < ? AND ended_at > ?"


def _rebuild_blocks(conn: sqlite3.Connection, start: datetime, end: datetime, now: datetime) -> int:
    """Delete the uncorrected blocks around the span and assemble them again from the ledger,
    leaving out locked time."""
    start, end = _rebuild_span(conn, start, end)
    conn.execute(
        "DELETE FROM blocks WHERE status = ? AND started_at < ? AND ended_at > ?",
        (BlockStatus.AUTO.value, utc_iso(end), utc_iso(start)),
    )
    locked = _locked_spans(conn, start, end)
    pieces = [piece for row in ledger_rows(conn, start, end) for piece in _pieces(row, locked)]
    stamp = utc_iso(now)
    written = 0
    for block in _assemble_blocks(pieces):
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
            log.warning(
                "block skipped: a corrected block holds part of it",
                extra=fields(start=started, end=ended),
            )
            continue
        conn.executemany(
            "INSERT INTO block_tags (block_id, tag) VALUES (?, ?)",
            ((cursor.lastrowid, tag) for tag in block.tags),
        )
        written += 1
    return written


def _rebuild_span(conn: sqlite3.Connection, start: datetime, end: datetime) -> Span:
    """The span widened to the uncorrected blocks touching it, then out to whole windows and the
    uncorrected blocks those overlap until nothing changes."""
    start, end = _widened(conn, _TOUCHING, start, end)
    while True:
        widened = _widened(conn, _OVERLAPPING, grid_floor(start), _grid_ceiling(end))
        if widened == (start, end):
            return widened
        start, end = widened


def _grid_ceiling(at: datetime) -> datetime:
    floored = grid_floor(at)
    return floored if floored == at else floored + CLASSIFICATION_WINDOW


def _widened(conn: sqlite3.Connection, query: str, start: datetime, end: datetime) -> Span:
    lowest, highest = conn.execute(
        query, (BlockStatus.AUTO.value, utc_iso(end), utc_iso(start))
    ).fetchone()
    if lowest is None:
        return start, end
    return min(start, to_utc(lowest)), max(end, to_utc(highest))


def _locked_spans(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[Span]:
    rows = conn.execute(
        "SELECT started_at, ended_at FROM blocks"
        " WHERE status = ? AND started_at < ? AND ended_at > ? ORDER BY started_at",
        (BlockStatus.CORRECTED.value, utc_iso(end), utc_iso(start)),
    )
    return [(to_utc(started), to_utc(ended)) for started, ended in rows]


@dataclass(frozen=True)
class _Piece:
    start: datetime
    end: datetime
    label: WindowLabel


def _pieces(row: LedgerRow, locked: Sequence[Span]) -> list[_Piece]:
    """The parts of a labelled window outside locked time."""
    if row.label is None:
        return []
    start, end = row.start, row.start + CLASSIFICATION_WINDOW
    pieces: list[_Piece] = []
    for locked_start, locked_end in locked:
        if locked_end <= start or locked_start >= end:
            continue
        if locked_start > start:
            pieces.append(_Piece(start, locked_start, row.label))
        start = max(start, locked_end)
    if start < end:
        pieces.append(_Piece(start, end, row.label))
    return pieces


def _assemble_blocks(pieces: Sequence[_Piece]) -> list[AssembledBlock]:
    """Labelled time with the same project and work type and no gap, one block per run of it."""
    runs: list[list[_Piece]] = []
    for piece in pieces:
        previous = runs[-1][-1] if runs else None
        if (
            previous is not None
            and previous.end == piece.start
            and _same_labels(previous.label, piece.label)
        ):
            runs[-1].append(piece)
        else:
            runs.append([piece])
    return [_merged(run) for run in runs]


def _same_labels(a: WindowLabel, b: WindowLabel) -> bool:
    return (a.project_id, a.work_type_id) == (b.project_id, b.work_type_id)


def _merged(run: Sequence[_Piece]) -> AssembledBlock:
    labels = [piece.label for piece in run]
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
        run[-1].end,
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
