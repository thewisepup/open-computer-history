"""Status reads skip history older than the source's longest observation, answering the same."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st
from projectors import no_signal

from computer_history.store import (
    Observation,
    connect,
    find_gaps,
    insert_observations,
    load_migrations,
    migrate,
    payload_values,
    screenshot_totals,
    utc_iso,
)
from computer_history.store.screenshots import StatusTotal

T0 = datetime(2026, 11, 17, 10, 0, tzinfo=UTC)
LENGTHS_MIGRATION = next(
    m for m in load_migrations() if m.name.endswith("_observation_lengths.sql")
)
AFK = '{"status": "afk"}'
RAW_INSERT = (
    "INSERT INTO observations (source, source_id, started_at, ended_at, payload, ingested_at)"
    " VALUES (?, ?, ?, ?, ?, 'x')"
)


def at(seconds: float) -> str:
    return utc_iso(T0 + timedelta(seconds=seconds))


def store(
    conn: sqlite3.Connection, spans: list[tuple[float, float]], source: str = "aw-afk"
) -> None:
    first = conn.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    observations = [
        Observation(source, str(first + n), at(start), at(end), AFK)
        for n, (start, end) in enumerate(spans)
    ]
    insert_observations(conn, observations, project=no_signal)


def longest(conn: sqlite3.Connection) -> dict[str, int | None]:
    return dict(conn.execute("SELECT source, longest_seconds FROM observation_lengths").fetchall())


@contextmanager
def memory_db() -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        migrate(conn)
        yield conn
    finally:
        conn.close()


def reads(conn: sqlite3.Connection, start: float, end: float) -> tuple[object, object]:
    window = T0 + timedelta(seconds=start), T0 + timedelta(seconds=end)
    return (
        find_gaps(conn, "aw-afk", *window),
        payload_values(conn, "aw-afk", *window, ("$.status",)),
    )


spans = st.lists(
    st.tuples(
        st.floats(-50_000, 5_000, allow_nan=False).map(lambda s: round(s, 6)),
        st.one_of(st.floats(0, 600), st.floats(600, 60_000)).map(lambda s: round(s, 6)),
    ).map(lambda span: (span[0], span[0] + span[1])),
    max_size=12,
)


@given(spans, st.floats(-10_000, 5_000), st.floats(0.001, 20_000))
@example([(-3_600.4, 0.2), (0.3, 0.3)], 0.25, 1.0)
@example([(-0.999999, 0.000001)], 0.0, 1.0)
def test_bounded_reads_answer_as_reads_of_all_history(
    stored: list[tuple[float, float]], start: float, length: float
) -> None:
    with memory_db() as conn:
        store(conn, stored)
        bounded = reads(conn, start, start + length)
        conn.execute("UPDATE observation_lengths SET longest_seconds = NULL")
        assert bounded == reads(conn, start, start + length)


def test_the_longest_length_rounds_up_and_only_grows(conn: sqlite3.Connection) -> None:
    store(conn, [(0.5, 10.2)])
    store(conn, [(0, 3)], source="aw-window")
    store(conn, [(0, 5)])

    assert longest(conn) == {"aw-afk": 11, "aw-window": 4}


def test_a_skipped_duplicate_leaves_the_longest_length_alone(conn: sqlite3.Connection) -> None:
    store(conn, [(0, 10)])
    duplicate = Observation("aw-afk", "0", at(0), at(1_000), AFK)
    insert_observations(conn, [duplicate], project=no_signal)

    assert longest(conn) == {"aw-afk": 11}


def vm_steps(conn: sqlite3.Connection, start: float, end: float) -> int:
    steps = [0]

    def stepped() -> int:
        steps[0] += 1
        return 0

    conn.set_progress_handler(stepped, 1)
    try:
        reads(conn, start, end)
    finally:
        conn.set_progress_handler(None, 1)
    return steps[0]


def test_reads_cost_the_same_however_much_older_history_there_is(
    conn: sqlite3.Connection,
) -> None:
    store(conn, [(m * 60, m * 60 + 60) for m in range(-120, 60)])
    day_before = vm_steps(conn, 0, 3_600)
    store(conn, [(m * 60, m * 60 + 60) for m in range(-30 * 24 * 60, -120)])
    month_before = vm_steps(conn, 0, 3_600)

    assert month_before < 1.1 * day_before


@pytest.mark.schema_rule
def test_the_migration_records_each_sources_longest_stored_observation(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    old = sqlite3.connect(path, isolation_level=None)
    migrate(old, [m for m in load_migrations() if m.version < LENGTHS_MIGRATION.version])
    old.executemany(
        RAW_INSERT,
        [
            ("aw-afk", "1", at(0), at(10), AFK),
            ("aw-afk", "2", at(100), at(100.5), AFK),
            ("aw-window", "3", at(0), at(7200), AFK),
            ("screenshot", "4", at(0), at(1), AFK),
            ("screenshot", "5", "", "", AFK),
        ],
    )
    old.close()

    conn = connect(path)
    try:
        assert longest(conn) == {"aw-afk": 11, "aw-window": 7201, "screenshot": None}
    finally:
        conn.close()


def grouped_totals(conn: sqlite3.Connection, since: str) -> dict[object, StatusTotal]:
    rows = conn.execute(
        "SELECT json_extract(payload, '$.status'), COUNT(*), SUM(json_extract(payload,"
        " '$.image_bytes')) FROM observations WHERE source = 'screenshot' AND started_at >= ?"
        " GROUP BY 1",
        (since,),
    )
    return {status: StatusTotal(count, summed or 0) for status, count, summed in rows}


shots = st.lists(
    st.tuples(
        st.integers(-100, 100),
        st.one_of(st.sampled_from(["kept", "duplicate", "no_permission"]), st.none(), st.just(7)),
        st.one_of(st.integers(0, 10_000), st.none()),
    ),
    max_size=30,
)


@given(shots, st.integers(-120, 120))
@example([(0, None, 5), (1, "kept", 3), (2, 7, None), (-5, "kept", 1)], 0)
def test_screenshot_totals_since_a_time_count_each_status_from_then_on(
    stored: list[tuple[int, object, int | None]], since: int
) -> None:
    with memory_db() as conn:
        conn.executemany(
            RAW_INSERT,
            [
                ("screenshot", str(n), at(t), at(t), json.dumps({"status": s, "image_bytes": b}))
                for n, (t, s, b) in enumerate(stored)
            ],
        )

        assert screenshot_totals(conn, since=T0 + timedelta(seconds=since)) == grouped_totals(
            conn, at(since)
        )
