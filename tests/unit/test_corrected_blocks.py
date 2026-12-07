"""Corrected blocks are locked: no run, re-label or redo changes, overlaps or merges into one."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from classify_history import KEYED_HOST, NOW, OTHER, PROJECT, ZONE, History, add_project
from cli_output import PinNow, RunCli
from fake_host import FakeHost
from fake_model import Label, LabellingModel, label
from hypothesis import given
from hypothesis import strategies as st

from computer_history.cli import app as cli_app
from computer_history.cli import classify as cli_classify
from computer_history.store import connect
from computer_history.store.classification import (
    CLASSIFICATION_WINDOW,
    DecidedWindow,
    WindowLabel,
    WindowOutcome,
    blocks_between,
    ledger_rows,
    record_correction,
    record_windows,
    start_run,
)
from computer_history.store.classification.blocks import BlockStatus, CorrectionOverlaps

START = datetime(2026, 11, 17, 18, 0, tzinfo=UTC)
SLOTS = 24
MINUTES = SLOTS * 5

Choice = tuple[str | None, bool] | None
BlockRow = tuple[float, float, str | None, BlockStatus]


def at(minute: float) -> datetime:
    return START + timedelta(minutes=minute)


def correct(conn: sqlite3.Connection, first: float, last: float, project_id: int | None) -> int:
    return record_correction(
        conn, at(first), at(last), project_id=project_id, work_type_id=None, tags=["x"], now=NOW
    )


def corrected_rows(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    rows = conn.execute(
        "SELECT b.*, (SELECT group_concat(tag) FROM block_tags WHERE block_id = b.id)"
        " FROM blocks AS b WHERE status = ? ORDER BY id",
        (BlockStatus.CORRECTED.value,),
    )
    return [tuple(row) for row in rows]


def record(conn: sqlite3.Connection, windows: Sequence[DecidedWindow]) -> None:
    """Record the windows in a new run, replacing any already on the ledger."""
    run_id = start_run(
        conn,
        started_at=NOW,
        range_start=START,
        range_end=at(MINUTES),
        model="fake",
        digest_version=1,
    )
    record_windows(conn, run_id, windows, now=NOW, replacing={window.start for window in windows})


def labelled(minutes: range, project_id: int | None) -> list[DecidedWindow]:
    return [
        DecidedWindow(
            at(minute), WindowOutcome.LABELLED, WindowLabel(project_id, None, 0.9, "s", ())
        )
        for minute in minutes
    ]


def blocks(conn: sqlite3.Connection) -> list[BlockRow]:
    return [
        (
            (block.started_at - START) / timedelta(minutes=1),
            (block.ended_at - START) / timedelta(minutes=1),
            block.project,
            block.status,
        )
        for block in blocks_between(conn, at(-MINUTES), at(2 * MINUTES))
    ]


def test_a_correction_off_the_grid_keeps_the_labelled_time_on_both_sides_through_relabel_and_redo(
    conn: sqlite3.Connection,
) -> None:
    project, other = add_project(conn, PROJECT), add_project(conn, OTHER)
    record(conn, labelled(range(0, 60, 5), project))
    correct(conn, 7, 52, other)
    before = corrected_rows(conn)

    for project_id, name in ((project, PROJECT), (other, OTHER), (other, OTHER)):
        record(conn, labelled(range(0, 60, 5), project_id))

        assert corrected_rows(conn) == before
        assert blocks(conn) == [
            (0, 7, name, BlockStatus.AUTO),
            (7, 52, OTHER, BlockStatus.CORRECTED),
            (52, 60, name, BlockStatus.AUTO),
        ]


def test_a_correction_overlapping_another_is_refused_and_changes_nothing(
    conn: sqlite3.Connection,
) -> None:
    correct(conn, 10, 20, None)
    before = list(conn.iterdump())

    with pytest.raises(CorrectionOverlaps):
        correct(conn, 15, 25, None)

    assert list(conn.iterdump()) == before


def test_an_id_a_rebuild_deleted_is_never_handed_to_another_block(
    conn: sqlite3.Connection,
) -> None:
    record(conn, labelled(range(0, 5, 5), None))
    [deleted] = [block.id for block in blocks_between(conn, at(0), at(MINUTES))]

    record(conn, labelled(range(5, 10, 5), None))

    [rebuilt] = [block.id for block in blocks_between(conn, at(0), at(MINUTES))]
    assert rebuilt > deleted


def test_a_correction_committed_while_a_run_waits_on_the_model_survives_its_write(
    run: RunCli,
    db_path: Path,
    conn: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    pin_now: PinNow,
    local_zone: Callable[[str], None],
) -> None:
    local_zone(ZONE)
    pin_now(NOW)
    add_project(conn, PROJECT)
    other = add_project(conn, OTHER)
    history = History(conn, START)
    history.active(0, 20)
    history.settle(20)
    committed: list[list[tuple[object, ...]]] = []

    def correct_then_answer(window: str) -> Label:
        if not committed:
            elsewhere = connect(db_path)
            try:
                correct(elsewhere, 5, 10, other)
                committed.append(corrected_rows(elsewhere))
            finally:
                elsewhere.close()
        return label(window, PROJECT)

    model = LabellingModel(correct_then_answer)
    monkeypatch.setattr(cli_classify, "OpenRouterClient", lambda key: model)
    code, _, err = run(
        cli_app.CODE_LOCATION,
        "classify",
        "--once",
        "--db-path",
        str(db_path),
        host=FakeHost(keychain=dict(KEYED_HOST)),
    )

    assert code == 0, err
    assert blocks(conn) == [
        (0, 5, PROJECT, BlockStatus.AUTO),
        (5, 10, OTHER, BlockStatus.CORRECTED),
        (10, 20, PROJECT, BlockStatus.AUTO),
    ]
    assert committed == [corrected_rows(conn)]


@dataclass(frozen=True)
class Record:
    """A run deciding windows by slot, replacing any already decided. A slot with no choice is
    decided AFK."""

    windows: tuple[tuple[int, Choice], ...]


@dataclass(frozen=True)
class Correct:
    """A correction from one minute to another, on top of whatever blocks are there."""

    first: int
    last: int


choices: st.SearchStrategy[Choice] = st.one_of(
    st.none(), st.tuples(st.sampled_from([None, PROJECT, OTHER]), st.booleans())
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
corrections = st.tuples(st.integers(0, MINUTES - 1), st.integers(1, 30)).map(
    lambda pair: Correct(pair[0], pair[0] + pair[1])
)
histories = st.lists(st.one_of(records, corrections), min_size=1, max_size=8)


@dataclass(frozen=True)
class Locked:
    conn: sqlite3.Connection
    label_of: Callable[[Choice], WindowLabel | None]


@pytest.fixture(scope="module")
def locked(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Locked]:
    """One database for every example, with two projects and a work type."""
    conn = connect(tmp_path_factory.mktemp("locked") / "history.db")
    ids = {PROJECT: add_project(conn, PROJECT), OTHER: add_project(conn, OTHER)}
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
        yield Locked(conn, label_of)
    finally:
        conn.close()


def decided(slot: int, label: WindowLabel | None) -> DecidedWindow:
    outcome = WindowOutcome.AFK if label is None else WindowOutcome.LABELLED
    return DecidedWindow(at(slot * 5), outcome, label)


def replay(locked: Locked, steps: Sequence[Record | Correct]) -> Iterator[Record | Correct]:
    """Start from no blocks or ledger rows, then apply each step and yield it once applied."""
    conn = locked.conn
    for table in ("block_tags", "blocks", "classification_windows", "classification_runs"):
        conn.execute(f"DELETE FROM {table}")
    for step in steps:
        if isinstance(step, Correct):
            try:
                correct(conn, step.first, step.last, None)
            except CorrectionOverlaps:
                continue
        else:
            record(conn, [decided(slot, locked.label_of(choice)) for slot, choice in step.windows])
        yield step


def labelled_time_outside(
    conn: sqlite3.Connection, spans: Sequence[tuple[datetime, datetime]]
) -> timedelta:
    total = timedelta(0)
    for row in ledger_rows(conn, at(-MINUTES), at(2 * MINUTES)):
        if row.label is None:
            continue
        start, end = row.start, row.start + CLASSIFICATION_WINDOW
        covered = sum(
            (
                min(end, last) - max(start, first)
                for first, last in spans
                if first < end and last > start
            ),
            timedelta(0),
        )
        total += end - start - covered
    return total


@given(histories)
def test_corrected_blocks_never_change_and_auto_blocks_cover_exactly_the_labelled_time_outside_them(
    locked: Locked, steps: list[Record | Correct]
) -> None:
    conn = locked.conn
    before: list[tuple[object, ...]] = []
    for step in replay(locked, steps):
        after = corrected_rows(conn)
        assert after == before if isinstance(step, Record) else after[: len(before)] == before
        before = after
        stored = blocks_between(conn, at(-MINUTES), at(2 * MINUTES))
        spans = [(block.started_at, block.ended_at) for block in stored]
        assert all(end <= later for (_, end), (later, _) in zip(spans, spans[1:], strict=False))
        corrected = [
            (b.started_at, b.ended_at) for b in stored if b.status is BlockStatus.CORRECTED
        ]
        edges = {edge for span in corrected for edge in span}
        auto = [(b.started_at, b.ended_at) for b in stored if b.status is BlockStatus.AUTO]
        assert all(
            start < end
            and all(
                (edge - START) % CLASSIFICATION_WINDOW == timedelta(0) or edge in edges
                for edge in (start, end)
            )
            for start, end in auto
        )
        assert sum((end - start for start, end in auto), timedelta(0)) == labelled_time_outside(
            conn, corrected
        )


def stored(conn: sqlite3.Connection) -> list[tuple[object, ...]]:
    return [
        (block.started_at, block.ended_at, block.project, block.work_type, block.confidence)
        + (block.summary, block.tags, block.status)
        for block in blocks_between(conn, at(-MINUTES), at(2 * MINUTES))
    ]


@given(histories, st.integers(0, SLOTS - 1), st.integers(1, SLOTS))
def test_re_running_a_range_is_a_no_op(
    locked: Locked, steps: list[Record | Correct], first: int, length: int
) -> None:
    for _ in replay(locked, steps):
        pass
    before = stored(locked.conn)

    rows = ledger_rows(locked.conn, at(first * 5), at((first + length) * 5))
    record(locked.conn, [DecidedWindow(row.start, row.outcome, row.label) for row in rows])

    assert stored(locked.conn) == before
