from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

import pytest
from classify_history import History
from cli_output import PinNow, RunCli
from fake_host import FakeHost
from fake_model import LabellingModel, batch_windows, label

from computer_history.classify import API_KEY_ACCOUNT, API_KEY_SERVICES, ModelClient
from computer_history.cli import app as cli_app
from computer_history.cli import classify as cli_classify
from computer_history.sources.activitywatch import AFK_SOURCE, WEB_SOURCE, WINDOW_SOURCE
from computer_history.sources.capture_spool import WINDOW_TEXT_SOURCE
from computer_history.store import (
    Profile,
    ProjectStatus,
    WindowOutcome,
    blocks_between,
    ledger_rows,
    window_record,
)
from computer_history.watchdog import Check, Finding, Reason, Verdict, WatchdogFile, WatchdogState

ZONE = "America/Los_Angeles"
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
KEY = "sk-or-v1-" + "0123456789abcdef" * 4
PROJECT = "Computer History"
OTHER = "Wedding"
ACTIVITYWATCH = ("aw-afk", "aw-web", "aw-window")


class Classify(Protocol):
    def __call__(self, model: ModelClient) -> tuple[int, list[str], str]: ...


@pytest.fixture
def spool(tmp_path: Path) -> Path:
    folder = tmp_path / "spool"
    folder.mkdir()
    return folder


@pytest.fixture
def classify(
    run: RunCli,
    db_path: Path,
    spool: Path,
    monkeypatch: pytest.MonkeyPatch,
    pin_now: PinNow,
    local_zone: Callable[[str], None],
) -> Classify:
    local_zone(ZONE)
    pin_now(NOW)
    host = FakeHost(keychain={(API_KEY_SERVICES[Profile.DEV], API_KEY_ACCOUNT): KEY})

    def go(model: ModelClient) -> tuple[int, list[str], str]:
        monkeypatch.setattr(cli_classify, "OpenRouterClient", lambda key: model)
        return run(
            cli_app.CODE_LOCATION,
            "classify",
            "--spool-path",
            str(spool),
            "--once",
            "--db-path",
            str(db_path),
            host=host,
        )

    return go


@pytest.fixture
def recent(conn: sqlite3.Connection) -> History:
    """History over the half hour before now, stored an hour before now."""
    history = History(conn, NOW - timedelta(minutes=30))
    history.ingested = NOW - timedelta(hours=1)
    return history


def outcomes(conn: sqlite3.Connection, history: History) -> dict[float, WindowOutcome]:
    rows = ledger_rows(conn, history.at(-60), history.at(24 * 60))
    return {(row.start - history.start).total_seconds() / 60: row.outcome for row in rows}


def missing(conn: sqlite3.Connection, history: History, minute: float) -> tuple[str, ...]:
    record = window_record(conn, history.at(minute))
    assert record is not None
    return record.missing_sources


def add_project(conn: sqlite3.Connection, name: str) -> None:
    conn.execute(
        "INSERT INTO projects (name, match_key, status, created_at)"
        " VALUES (?, ?, ?, '2026-11-01T00:00:00.000000Z')",
        (name, name.lower(), ProjectStatus.CONFIRMED.value),
    )


def test_a_window_ending_after_any_working_streams_settled_until_is_not_taken(
    classify: Classify, conn: sqlite3.Connection, recent: History
) -> None:
    recent.active(0, 20)
    recent.settle(20, WINDOW_SOURCE, WEB_SOURCE)
    recent.settle(12, AFK_SOURCE)
    model = LabellingModel()

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [recent.key(0), recent.key(5)]
    ]
    assert outcomes(conn, recent) == {0: WindowOutcome.LABELLED, 5: WindowOutcome.LABELLED}


def test_a_stalled_activitywatch_is_not_waited_on_and_windows_after_it_are_marked_missing_it(
    classify: Classify, run: RunCli, db_path: Path, conn: sqlite3.Connection, recent: History
) -> None:
    recent.ingested = NOW - timedelta(hours=2)
    recent.active(0, 10)
    recent.settle(10)
    recent.ingested = NOW - timedelta(minutes=1)
    recent.window_text(12, app="Notes")
    recent.window_text(17, app="Notes")
    model = LabellingModel()

    code, out, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [recent.key(0), recent.key(5), recent.key(10), recent.key(15)]
    ]
    assert outcomes(conn, recent) == {
        0: WindowOutcome.LABELLED,
        5: WindowOutcome.LABELLED,
        10: WindowOutcome.LABELLED,
        15: WindowOutcome.LABELLED,
        20: WindowOutcome.UNOBSERVED,
        25: WindowOutcome.UNOBSERVED,
    }
    assert [missing(conn, recent, minute) for minute in range(0, 30, 5)] == [
        (),
        (),
        ACTIVITYWATCH,
        ACTIVITYWATCH,
        ACTIVITYWATCH,
        ACTIVITYWATCH,
    ]
    assert out[2] == "  decided without aw-afk (4), aw-web (4), aw-window (4)"
    code, out, err = run(
        cli_app.CODE_LOCATION,
        "classify",
        "inspect",
        "--window",
        recent.at(20).isoformat(),
        "--db-path",
        str(db_path),
    )
    assert code == 0, err
    assert out[2:4] == [
        "Ledger: unobserved by run 1, attempt 1",
        "  decided without: aw-afk, aw-web, aw-window",
    ]


def test_activitywatch_not_moving_for_less_than_two_hours_still_holds_windows_back(
    classify: Classify, conn: sqlite3.Connection, recent: History
) -> None:
    recent.ingested = NOW - timedelta(hours=2) + timedelta(seconds=1)
    recent.active(0, 10)
    recent.settle(10)
    recent.window_text(12)

    code, _, err = classify(LabellingModel())

    assert code == 0, err
    assert outcomes(conn, recent) == {0: WindowOutcome.LABELLED, 5: WindowOutcome.LABELLED}


def watchdog_says(
    db_path: Path, verdict: Verdict, *, last_seen: datetime, ran_at: datetime
) -> None:
    reason = Reason.SILENT if verdict is Verdict.PROBLEM else Reason.RECORDING
    finding = Finding(Check.CAPTURE_AGENT, verdict, reason, last_seen)
    WatchdogFile.beside(db_path).write(
        WatchdogState(ran_at=ran_at, watching_since=ran_at, findings=(finding,))
    )


@pytest.mark.parametrize(
    ("verdict", "ran_at", "marked"),
    [
        (Verdict.PROBLEM, NOW, ("ax-text",)),
        (Verdict.OK, NOW, ()),
        (Verdict.PROBLEM, NOW - timedelta(minutes=10), ()),
    ],
    ids=["dead", "alive", "watchdog-stopped"],
)
def test_windows_after_a_dead_capture_agent_last_recorded_are_labelled_and_marked_missing_it(
    classify: Classify,
    conn: sqlite3.Connection,
    db_path: Path,
    recent: History,
    verdict: Verdict,
    ran_at: datetime,
    marked: tuple[str, ...],
) -> None:
    recent.active(0, 15)
    recent.window_text(3)
    recent.settle(15)
    recent.settle(3, WINDOW_TEXT_SOURCE)
    watchdog_says(db_path, verdict, last_seen=recent.at(5), ran_at=ran_at)

    code, _, err = classify(LabellingModel())

    assert code == 0, err
    assert set(outcomes(conn, recent).values()) == {WindowOutcome.LABELLED}
    assert [missing(conn, recent, minute) for minute in (0, 5, 10)] == [(), marked, marked]


def test_a_stream_that_never_reported_neither_holds_windows_back_nor_marks_them(
    classify: Classify, conn: sqlite3.Connection, db_path: Path, recent: History
) -> None:
    recent.active(0, 10)
    recent.settle(10, WINDOW_SOURCE, AFK_SOURCE)
    watchdog_says(db_path, Verdict.PROBLEM, last_seen=recent.at(0), ran_at=NOW)

    code, _, err = classify(LabellingModel())

    assert code == 0, err
    assert outcomes(conn, recent) == {0: WindowOutcome.LABELLED, 5: WindowOutcome.LABELLED}
    assert [missing(conn, recent, minute) for minute in (0, 5)] == [(), ()]


def test_finished_spool_files_hold_windows_back_to_the_newest_stored_capture(
    classify: Classify, conn: sqlite3.Connection, spool: Path, recent: History
) -> None:
    recent.active(0, 20)
    recent.window_text(8)
    recent.settle(20)
    recent.settle(8, WINDOW_TEXT_SOURCE)
    waiting = spool / "20261118T114500.000000Z.jsonl"
    waiting.write_text("")

    code, _, err = classify(LabellingModel())

    assert code == 0, err
    assert outcomes(conn, recent) == {0: WindowOutcome.LABELLED}
    waiting.unlink()
    model = LabellingModel()

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [recent.key(5), recent.key(10), recent.key(15)]
    ]


def test_a_window_without_an_afk_verdict_is_classified_with_captures_and_unobserved_without(
    classify: Classify, conn: sqlite3.Connection, recent: History
) -> None:
    recent.focus(0, 10)
    recent.window_text(2)
    recent.settle(10)
    model = LabellingModel()

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [[recent.key(0)]]
    assert outcomes(conn, recent) == {0: WindowOutcome.LABELLED, 5: WindowOutcome.UNOBSERVED}


def test_late_data_for_a_missing_stream_redoes_exactly_the_windows_marked_missing_it(
    classify: Classify,
    conn: sqlite3.Connection,
    pin_now: PinNow,
    recent: History,
) -> None:
    add_project(conn, PROJECT)
    add_project(conn, OTHER)
    recent.ingested = NOW - timedelta(hours=3)
    recent.active(0, 10)
    recent.settle(10)
    recent.ingested = NOW - timedelta(minutes=1)
    recent.window_text(12)
    assert classify(LabellingModel(lambda window: label(window, PROJECT)))[0] == 0
    assert [
        (b.started_at, b.ended_at) for b in blocks_between(conn, NOW - timedelta(hours=1), NOW)
    ] == [(recent.at(0), recent.at(15))]
    recent.ingested = NOW + timedelta(minutes=5)
    recent.active(10, 20)
    recent.afk(20, 30, afk=True)
    recent.tab(0, 5, "https://example.com/late")
    recent.settle(30)
    pin_now(NOW + timedelta(minutes=10))
    model = LabellingModel(lambda window: label(window, OTHER))

    code, out, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [recent.key(10), recent.key(15)]
    ]
    assert outcomes(conn, recent) == {
        0: WindowOutcome.LABELLED,
        5: WindowOutcome.LABELLED,
        10: WindowOutcome.LABELLED,
        15: WindowOutcome.LABELLED,
        20: WindowOutcome.AFK,
        25: WindowOutcome.AFK,
    }
    assert [missing(conn, recent, minute) for minute in range(0, 30, 5)] == [()] * 6
    assert [
        (b.started_at, b.ended_at, b.project)
        for b in blocks_between(conn, NOW - timedelta(hours=1), NOW)
    ] == [(recent.at(0), recent.at(10), PROJECT), (recent.at(10), recent.at(20), OTHER)]
    assert out[2] == "  4 windows taken again: late data for a source they were decided without"


def test_the_newest_day_runs_first_and_each_day_oldest_first(
    classify: Classify, conn: sqlite3.Connection
) -> None:
    history = History(conn, datetime(2026, 11, 17, 18, 0, tzinfo=UTC))
    yesterday, today = 0, 15 * 60
    history.active(yesterday, yesterday + 5)
    history.active(today, today + 5)
    history.active(today + 60, today + 65)
    history.settle(today + 65)
    model = LabellingModel()

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [history.key(today)],
        [history.key(today + 60)],
        [history.key(yesterday)],
    ]
