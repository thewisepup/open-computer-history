"""Corrected blocks are walls: no run, re-label or redo changes, overlaps or merges into one."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from classify_history import History
from cli_output import PinNow, RunCli
from fake_host import FakeHost
from fake_model import Label, LabellingModel, label
from hypothesis import given
from hypothesis import strategies as st

from computer_history.classify import API_KEY_ACCOUNT, API_KEY_SERVICES
from computer_history.cli import app as cli_app
from computer_history.cli import classify as cli_classify
from computer_history.store import (
    CLASSIFICATION_WINDOW,
    DecidedWindow,
    Profile,
    ProjectStatus,
    WindowLabel,
    WindowOutcome,
    blocks_between,
    connect,
    ledger_rows,
    record_windows,
    start_run,
    utc_iso,
)
from computer_history.store.blocks import BlockStatus

START = datetime(2026, 11, 17, 18, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
SLOTS = 24
CODING = "Computer History"
WEDDING = "Wedding"

Span = tuple[int, int]
Choice = tuple[str | None, bool] | None
LabelOf = Callable[[Choice], WindowLabel | None]
BlockRow = tuple[float, float, str | None, BlockStatus]


def at(slot: float) -> datetime:
    return START + CLASSIFICATION_WINDOW * slot


def add_project(conn: sqlite3.Connection, name: str) -> int:
    cursor = conn.execute(
        "INSERT INTO projects (name, match_key, status, created_at)"
        " VALUES (?, ?, ?, '2026-11-01T00:00:00.000000Z')",
        (name, name.lower(), ProjectStatus.CONFIRMED.value),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def correct(conn: sqlite3.Connection, span: Span, project_id: int | None) -> None:
    """Store a corrected block with a tag over the slots, as a correction would."""
    cursor = conn.execute(
        "INSERT INTO blocks (started_at, ended_at, project_id, confidence, status, summary,"
        " created_at, updated_at) VALUES (?, ?, ?, 1.0, ?, 'Fixed by hand', ?, ?)",
        (
            utc_iso(at(span[0])),
            utc_iso(at(span[1])),
            project_id,
            BlockStatus.CORRECTED.value,
            utc_iso(START),
            utc_iso(START),
        ),
    )
    conn.execute("INSERT INTO block_tags VALUES (?, 'by-hand')", (cursor.lastrowid,))


def corrected_rows(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    rows = conn.execute(
        "SELECT b.*, (SELECT group_concat(tag) FROM block_tags WHERE block_id = b.id)"
        " FROM blocks AS b WHERE status = ? ORDER BY id",
        (BlockStatus.CORRECTED.value,),
    )
    return [tuple(row) for row in rows]


def record(conn: sqlite3.Connection, windows: Sequence[DecidedWindow]) -> None:
    """Record the windows in a new run, redoing any already on the ledger."""
    conn.executemany(
        "DELETE FROM classification_windows WHERE window_start = ?",
        ((utc_iso(window.start),) for window in windows),
    )
    run_id = start_run(
        conn, started_at=NOW, range_start=START, range_end=at(SLOTS), model="fake", digest_version=1
    )
    record_windows(conn, run_id, windows, now=NOW)


def labelled(slots: range, project_id: int | None) -> list[DecidedWindow]:
    return [
        DecidedWindow(at(slot), WindowOutcome.LABELLED, WindowLabel(project_id, None, 0.9, "s", ()))
        for slot in slots
    ]


def blocks(conn: sqlite3.Connection) -> list[BlockRow]:
    return [
        (
            (block.started_at - START) / CLASSIFICATION_WINDOW,
            (block.ended_at - START) / CLASSIFICATION_WINDOW,
            block.project,
            block.status,
        )
        for block in blocks_between(conn, at(-SLOTS), at(2 * SLOTS))
    ]


def test_a_run_relabel_and_redo_leave_a_corrected_block_alone_and_split_around_it(
    conn: sqlite3.Connection,
) -> None:
    coding, wedding = add_project(conn, CODING), add_project(conn, WEDDING)
    correct(conn, (2, 4), coding)
    before = corrected_rows(conn)

    for project_id, project in ((coding, CODING), (wedding, WEDDING), (wedding, WEDDING)):
        record(conn, labelled(range(6), project_id))

        assert corrected_rows(conn) == before
        assert blocks(conn) == [
            (0, 2, project, BlockStatus.AUTO),
            (2, 4, CODING, BlockStatus.CORRECTED),
            (4, 6, project, BlockStatus.AUTO),
        ]


def test_a_rebuild_takes_back_the_time_a_correction_landed_on_inside_an_auto_block(
    conn: sqlite3.Connection,
) -> None:
    coding = add_project(conn, CODING)
    record(conn, labelled(range(6), coding))
    correct(conn, (2, 4), None)

    record(conn, labelled(range(6, 7), coding))

    assert blocks(conn) == [
        (0, 2, CODING, BlockStatus.AUTO),
        (2, 4, None, BlockStatus.CORRECTED),
        (4, 7, CODING, BlockStatus.AUTO),
    ]


def test_an_id_a_rebuild_deleted_is_never_handed_to_another_block(
    conn: sqlite3.Connection,
) -> None:
    record(conn, labelled(range(1), None))
    [deleted] = [block.id for block in blocks_between(conn, at(0), at(SLOTS))]

    record(conn, labelled(range(1, 2), None))

    [rebuilt] = [block.id for block in blocks_between(conn, at(0), at(SLOTS))]
    assert rebuilt > deleted


def test_a_correction_committed_while_a_run_waits_on_the_model_survives_its_write(
    run: RunCli,
    db_path: Path,
    conn: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    pin_now: PinNow,
    local_zone: Callable[[str], None],
) -> None:
    local_zone("America/Los_Angeles")
    pin_now(NOW)
    add_project(conn, CODING)
    wedding = add_project(conn, WEDDING)
    history = History(conn, START)
    history.active(0, 20)
    history.settle(20)
    committed: list[list[tuple[object, ...]]] = []

    def correct_then_answer(window: str) -> Label:
        if not committed:
            other = connect(db_path)
            try:
                correct(other, (1, 2), wedding)
                committed.append(corrected_rows(other))
            finally:
                other.close()
        return label(window, CODING)

    model = LabellingModel(correct_then_answer)
    monkeypatch.setattr(cli_classify, "OpenRouterClient", lambda key: model)
    keychain = {(API_KEY_SERVICES[Profile.DEV], API_KEY_ACCOUNT): "sk-or-v1-" + "0" * 64}
    code, _, err = run(
        cli_app.CODE_LOCATION,
        "classify",
        "--once",
        "--db-path",
        str(db_path),
        host=FakeHost(keychain=keychain),
    )

    assert code == 0, err
    assert blocks(conn) == [
        (0, 1, CODING, BlockStatus.AUTO),
        (1, 2, WEDDING, BlockStatus.CORRECTED),
        (2, 4, CODING, BlockStatus.AUTO),
    ]
    assert committed == [corrected_rows(conn)]


@dataclass(frozen=True)
class Record:
    """A run deciding the slots, redoing any already decided; a None choice decides one AFK."""

    windows: tuple[tuple[int, Choice], ...]


@dataclass(frozen=True)
class Correct:
    """A correction landing on the slots, skipped where a block already is."""

    span: Span


choices: st.SearchStrategy[Choice] = st.one_of(
    st.none(), st.tuples(st.sampled_from([None, CODING, WEDDING]), st.booleans())
)
records = st.builds(
    Record,
    st.lists(
        st.tuples(st.integers(0, SLOTS - 1), choices),
        min_size=1,
        max_size=10,
        unique_by=lambda window: window[0],
    ).map(tuple),
)
corrections = st.builds(
    Correct,
    st.tuples(st.integers(0, SLOTS - 1), st.integers(1, 4)).map(
        lambda pair: (pair[0], pair[0] + pair[1])
    ),
)
histories = st.lists(st.one_of(records, corrections), min_size=1, max_size=8)


@dataclass(frozen=True)
class Walls:
    conn: sqlite3.Connection
    label_of: LabelOf


@pytest.fixture(scope="module")
def walls(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Walls]:
    """One database for every example, with two projects and a work type."""
    conn = connect(tmp_path_factory.mktemp("walls") / "history.db")
    ids = {CODING: add_project(conn, CODING), WEDDING: add_project(conn, WEDDING)}
    work_type = conn.execute(
        "INSERT INTO work_types (name, match_key, definition, status, created_at)"
        " VALUES ('coding', 'coding', 'writing code', 'active', '2026-11-01T00:00:00.000000Z')"
    ).lastrowid

    def label_of(choice: Choice) -> WindowLabel | None:
        if choice is None:
            return None
        project, typed = choice
        project_id = None if project is None else ids[project]
        return WindowLabel(project_id, work_type if typed else None, 0.8, "s", ("t",))

    try:
        yield Walls(conn, label_of)
    finally:
        conn.close()


def decided(slot: int, label: WindowLabel | None) -> DecidedWindow:
    outcome = WindowOutcome.AFK if label is None else WindowOutcome.LABELLED
    return DecidedWindow(at(slot), outcome, label)


def replay(walls: Walls, steps: Sequence[Record | Correct]) -> Iterator[Record | Correct]:
    """Start from no blocks or ledger rows, then apply each step and yield it once applied."""
    conn = walls.conn
    for table in ("block_tags", "blocks", "classification_windows", "classification_runs"):
        conn.execute(f"DELETE FROM {table}")
    for step in steps:
        if isinstance(step, Correct):
            if blocks_between(conn, at(step.span[0]), at(step.span[1])):
                continue
            correct(conn, step.span, None)
        else:
            record(conn, [decided(slot, walls.label_of(choice)) for slot, choice in step.windows])
        yield step


def on_grid(instant: datetime) -> bool:
    return (instant - START) % CLASSIFICATION_WINDOW == timedelta(0)


@given(histories)
def test_corrected_blocks_never_change_and_blocks_never_overlap_or_leave_the_grid(
    walls: Walls, steps: list[Record | Correct]
) -> None:
    before: list[tuple[object, ...]] = []
    for step in replay(walls, steps):
        if isinstance(step, Record):
            assert corrected_rows(walls.conn) == before
        before = corrected_rows(walls.conn)
        spans = [
            (block.started_at, block.ended_at)
            for block in blocks_between(walls.conn, at(-SLOTS), at(2 * SLOTS))
        ]
        assert all(on_grid(start) and on_grid(end) and start < end for start, end in spans)
        assert all(end <= later for (_, end), (later, _) in zip(spans, spans[1:], strict=False))


def stored(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return [
        (block.started_at, block.ended_at, block.project, block.work_type, block.confidence)
        + (block.summary, block.tags, block.status)
        for block in blocks_between(conn, at(-SLOTS), at(2 * SLOTS))
    ]


@given(histories, st.integers(0, SLOTS - 1), st.integers(1, SLOTS))
def test_re_running_a_range_is_a_no_op(
    walls: Walls, steps: list[Record | Correct], first: int, length: int
) -> None:
    for _ in replay(walls, steps):
        pass
    before = stored(walls.conn)

    rows = ledger_rows(walls.conn, at(first), at(first + length))
    record(walls.conn, [DecidedWindow(row.start, row.outcome, row.label) for row in rows])

    assert stored(walls.conn) == before
