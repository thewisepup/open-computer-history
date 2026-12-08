from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

import pytest
from classify_history import (
    KEYED_HOST,
    NOW,
    OTHER,
    PROJECT,
    ZONE,
    History,
    add_project,
    outcomes,
)
from cli_output import STATUS, PinNow, RunCli, section
from fake_host import FakeHost
from fake_model import (
    FakeModel,
    LabellingModel,
    batch_windows,
    label,
    labels_reply,
    timed_out,
)
from spool_records import spool_line

from computer_history.classify import (
    ModelClient,
    ModelReply,
    ModelRequest,
    SourceHealth,
    add_new_work_types,
    read_settings,
)
from computer_history.classify.awake import awake_for
from computer_history.classify.run import (
    BATCH_ATTEMPTS,
    ClassifyFailed,
    FailedAfterStart,
    classify_once,
)
from computer_history.classify.startup import STARTUP_GRACE, GateWait
from computer_history.classify.windows import STALLED_AFTER, STARTUP_WAIT, observe_windows
from computer_history.cli import app as cli_app
from computer_history.cli import classify as cli_classify
from computer_history.cli import formatting
from computer_history.sources.activitywatch import AFK_SOURCE, WEB_SOURCE, WINDOW_SOURCE
from computer_history.sources.capture_spool import (
    SCREENSHOT_SOURCE,
    WINDOW_TEXT_SOURCE,
    RecordKind,
)
from computer_history.store.classification import (
    NewWorkType,
    WindowOutcome,
    blocks_between,
    queue_bootstrap,
    window_record,
)
from computer_history.store.classification.ledger import MAX_WINDOW_ATTEMPTS
from computer_history.watchdog import Check, Finding, Reason, Verdict, WatchdogFile, WatchdogState

ACTIVITYWATCH = tuple(sorted((AFK_SOURCE, WEB_SOURCE, WINDOW_SOURCE)))
STALE = NOW - timedelta(hours=2)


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
            host=FakeHost(keychain=dict(KEYED_HOST)),
        )

    return go


@pytest.fixture
def recent(conn: sqlite3.Connection) -> History:
    """History over the half hour before now, stored an hour before now."""
    history = History(conn, NOW - timedelta(minutes=30))
    history.ingested = NOW - timedelta(hours=1)
    return history


def missing(conn: sqlite3.Connection, history: History, minute: float) -> tuple[str, ...]:
    record = window_record(conn, history.at(minute))
    assert record is not None
    return record.missing_streams


def watchdog_says(
    db_path: Path, *problems: tuple[Check, datetime | None], ran_at: datetime = NOW
) -> None:
    """The watchdog, running for a day, ran at the instant and found each check a problem, last
    seen working then."""
    findings = tuple(
        Finding(check, Verdict.PROBLEM, Reason.SILENT, last_seen) for check, last_seen in problems
    )
    WatchdogFile.beside(db_path).write(
        WatchdogState(ran_at=ran_at, watching_since=ran_at - timedelta(days=1), findings=findings)
    )


def stalled_activitywatch(history: History, db_path: Path, *, settled: float) -> None:
    """ActivityWatch active until the minute and settled to it two hours ago, and the watchdog
    saying it stopped reporting."""
    stored = history.ingested
    history.ingested = STALE
    history.active(0, settled)
    history.settle(settled)
    history.ingested = stored
    watchdog_says(db_path, (Check.ACTIVITYWATCH, history.at(settled)))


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
    stalled_activitywatch(recent, db_path, settled=10)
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
        *[ACTIVITYWATCH] * 4,
    ]
    assert out[2] == "  decided without " + ", ".join(f"{s} (4)" for s in ACTIVITYWATCH)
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
        f"  decided without: {', '.join(ACTIVITYWATCH)}",
    ]


@pytest.mark.parametrize(
    ("verdict", "moved_at", "ran_at"),
    [
        (Verdict.OK, NOW - timedelta(hours=2, minutes=30), NOW),
        (Verdict.PROBLEM, STALE + timedelta(seconds=1), NOW),
        (Verdict.PROBLEM, STALE, NOW - timedelta(minutes=10)),
    ],
    ids=["one-long-event", "down-under-two-hours", "watchdog-stopped"],
)
def test_activitywatch_still_holds_windows_back_unless_down_and_unmoved_for_two_hours(
    classify: Classify,
    conn: sqlite3.Connection,
    db_path: Path,
    recent: History,
    verdict: Verdict,
    moved_at: datetime,
    ran_at: datetime,
) -> None:
    recent.ingested = moved_at
    recent.active(0, 10)
    recent.settle(10)
    recent.window_text(12)
    finding = Finding(Check.ACTIVITYWATCH, verdict, Reason.RECORDING, NOW)
    WatchdogFile.beside(db_path).write(WatchdogState(ran_at=ran_at, findings=(finding,)))

    code, _, err = classify(LabellingModel())

    assert code == 0, err
    assert outcomes(conn, recent) == {0: WindowOutcome.LABELLED, 5: WindowOutcome.LABELLED}


@pytest.mark.parametrize(
    ("problems", "ran_at", "marked"),
    [
        ([Check.CAPTURE_AGENT], NOW, (WINDOW_TEXT_SOURCE,)),
        ([], NOW, ()),
        ([Check.CAPTURE_AGENT], NOW - timedelta(minutes=10), ()),
    ],
    ids=["dead", "alive", "watchdog-stopped"],
)
def test_windows_after_a_dead_capture_agent_last_recorded_are_labelled_and_marked_missing_it(
    classify: Classify,
    conn: sqlite3.Connection,
    db_path: Path,
    recent: History,
    problems: list[Check],
    ran_at: datetime,
    marked: tuple[str, ...],
) -> None:
    recent.active(0, 15)
    recent.window_text(3)
    recent.settle(15)
    recent.settle(3, WINDOW_TEXT_SOURCE)
    watchdog_says(db_path, *((check, recent.at(5)) for check in problems), ran_at=ran_at)

    code, _, err = classify(LabellingModel())

    assert code == 0, err
    assert set(outcomes(conn, recent).values()) == {WindowOutcome.LABELLED}
    assert [missing(conn, recent, minute) for minute in (0, 5, 10)] == [(), marked, marked]


def test_a_stream_that_never_reported_neither_holds_windows_back_nor_marks_them(
    classify: Classify, conn: sqlite3.Connection, db_path: Path, recent: History
) -> None:
    recent.active(0, 10)
    recent.settle(10, WINDOW_SOURCE, AFK_SOURCE)
    watchdog_says(db_path, (Check.CAPTURE_AGENT, recent.at(0)))

    code, _, err = classify(LabellingModel())

    assert code == 0, err
    assert outcomes(conn, recent) == {0: WindowOutcome.LABELLED, 5: WindowOutcome.LABELLED}
    assert [missing(conn, recent, minute) for minute in (0, 5)] == [(), ()]


def finished_file(spool: Path, at: datetime) -> Path:
    path = spool / f"{at:%Y%m%dT%H%M%S.%f}Z.jsonl"
    path.write_text("")
    return path


def test_finished_spool_files_hold_windows_back_to_the_newest_stored_capture(
    classify: Classify, conn: sqlite3.Connection, spool: Path, recent: History
) -> None:
    recent.active(0, 20)
    recent.window_text(8)
    recent.settle(20)
    recent.settle(8, WINDOW_TEXT_SOURCE)
    recent.settle(-7 * 24 * 60, SCREENSHOT_SOURCE)
    waiting = finished_file(spool, NOW - timedelta(minutes=1))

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


@pytest.mark.parametrize("spool_fault", ["stuck", "unreadable"])
def test_a_stuck_or_unreadable_spool_holds_nothing_back_and_marks_windows_after_the_newest_capture(
    classify: Classify,
    conn: sqlite3.Connection,
    spool: Path,
    recent: History,
    spool_fault: str,
) -> None:
    recent.active(0, 20)
    recent.window_text(8)
    recent.settle(20)
    recent.settle(8, WINDOW_TEXT_SOURCE)
    if spool_fault == "stuck":
        finished_file(spool, STALE)
    else:
        spool.rmdir()
        spool.write_text("")

    code, _, err = classify(LabellingModel())

    assert code == 0, err
    assert set(outcomes(conn, recent)) == {0, 5, 10, 15}
    assert [missing(conn, recent, minute) for minute in (0, 5, 10, 15)] == [
        (),
        *[(WINDOW_TEXT_SOURCE,)] * 3,
    ]


def test_windows_after_the_newest_capture_while_the_open_spool_file_holds_records_are_marked(
    classify: Classify, conn: sqlite3.Connection, db_path: Path, spool: Path, recent: History
) -> None:
    stalled_activitywatch(recent, db_path, settled=0)
    recent.window_text(6)
    recent.settle(6, WINDOW_TEXT_SOURCE)
    (spool / "open.part").write_text(spool_line(None, recent.at(12)) + "\n")
    assert classify(LabellingModel())[0] == 0
    assert missing(conn, recent, 0) == ACTIVITYWATCH
    assert missing(conn, recent, 5) == tuple(sorted((*ACTIVITYWATCH, WINDOW_TEXT_SOURCE)))
    assert missing(conn, recent, 10) == tuple(sorted((*ACTIVITYWATCH, WINDOW_TEXT_SOURCE)))
    assert outcomes(conn, recent)[10] == WindowOutcome.UNOBSERVED
    (spool / "open.part").write_text("")
    recent.ingested = NOW + timedelta(minutes=1)
    recent.window_text(12)
    recent.settle(12, WINDOW_TEXT_SOURCE)
    model = LabellingModel()

    code, out, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [[recent.key(10)]]
    assert outcomes(conn, recent)[10] == WindowOutcome.LABELLED
    assert out[2] == "  1 window taken again for late data"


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


def test_captures_stand_in_for_attendance_and_focus_only_where_activitywatch_has_none(
    conn: sqlite3.Connection, recent: History
) -> None:
    recent.active(0, 7)
    recent.window_text(6)
    recent.window_text(8, app="Notes")

    [window] = observe_windows(conn, [recent.at(5)])

    assert (window.attended_seconds, window.unobserved_seconds) == (240, 60)
    assert {app.app: app.seconds for app in window.apps} == {"Cursor": 120, "Notes": 120}


def late_data_run(
    classify: Classify, conn: sqlite3.Connection, db_path: Path, history: History
) -> None:
    """A run labelling everything Computer History while ActivityWatch is stalled at minute 10,
    then ActivityWatch catching up: active to minute 20, AFK to 30, and a late tab at minute 0."""
    add_project(conn, PROJECT)
    add_project(conn, OTHER)
    stalled_activitywatch(history, db_path, settled=10)
    history.ingested = NOW - timedelta(minutes=1)
    history.window_text(12)
    assert classify(LabellingModel(lambda window: label(window, PROJECT)))[0] == 0
    history.ingested = NOW + timedelta(minutes=5)
    history.active(10, 20)
    history.afk(20, 30, afk=True)
    history.tab(0, 5, "https://example.com/late")
    history.settle(30)
    WatchdogFile.beside(db_path).write(WatchdogState(ran_at=NOW + timedelta(minutes=10)))


def blocks(conn: sqlite3.Connection, history: History) -> list[tuple[float, float, str | None]]:
    return [
        (
            (block.started_at - history.start).total_seconds() / 60,
            (block.ended_at - history.start).total_seconds() / 60,
            block.project,
        )
        for block in blocks_between(conn, history.at(-60), history.at(60))
    ]


def test_late_data_for_a_missing_stream_redoes_exactly_the_windows_marked_missing_it(
    classify: Classify, conn: sqlite3.Connection, db_path: Path, pin_now: PinNow, recent: History
) -> None:
    late_data_run(classify, conn, db_path, recent)
    assert blocks(conn, recent) == [(0, 15, PROJECT)]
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
    assert blocks(conn, recent) == [(0, 10, PROJECT), (10, 20, OTHER)]
    assert out[2] == "  4 windows taken again for late data"


def test_a_window_taken_again_keeps_its_label_until_the_new_one_is_written(
    classify: Classify, conn: sqlite3.Connection, db_path: Path, pin_now: PinNow, recent: History
) -> None:
    late_data_run(classify, conn, db_path, recent)
    pin_now(NOW + timedelta(minutes=10))

    code, _, err = classify(FakeModel(*[timed_out() for _ in range(BATCH_ATTEMPTS + 1)]))

    assert code == 1
    assert "a model call failed (ModelTimeout)" in err
    assert outcomes(conn, recent) == {
        0: WindowOutcome.LABELLED,
        5: WindowOutcome.LABELLED,
        10: WindowOutcome.LABELLED,
        15: WindowOutcome.UNOBSERVED,
        20: WindowOutcome.AFK,
        25: WindowOutcome.AFK,
    }
    assert missing(conn, recent, 10) == ACTIVITYWATCH
    assert blocks(conn, recent) == [(0, 15, PROJECT)]


class LeavesOutOnce(ModelClient):
    """Labels every window as coding, except that its first reply leaves one window out."""

    def __init__(self, left_out: str) -> None:
        self.left_out = left_out
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        windows = batch_windows(request)
        if len(self.requests) == 1:
            windows = [window for window in windows if window != self.left_out]
        return labels_reply(*({**label(window), "work_type": "coding"} for window in windows))


def test_a_window_whose_late_redo_failed_is_still_labelled_again_by_the_bootstrap(
    classify: Classify, conn: sqlite3.Connection, db_path: Path, pin_now: PinNow, recent: History
) -> None:
    late_data_run(classify, conn, db_path, recent)
    add_new_work_types(conn, [NewWorkType("coding", "writing code")], now=NOW)
    queue_bootstrap(conn, now=NOW)
    pin_now(NOW + timedelta(minutes=10))
    model = LeavesOutOnce(recent.key(10))

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [recent.key(10), recent.key(15)],
        [recent.key(0), recent.key(5), recent.key(10)],
    ]
    record = window_record(conn, recent.at(10))
    assert record is not None and record.work_type == "coding"


def test_a_failed_redo_keeps_the_old_row_and_stops_after_the_last_attempt(
    classify: Classify, conn: sqlite3.Connection, db_path: Path, pin_now: PinNow, recent: History
) -> None:
    late_data_run(classify, conn, db_path, recent)
    before = {m: outcomes(conn, recent)[m] for m in (10, 15)}
    pin_now(NOW + timedelta(minutes=10))
    bad = labels_reply(label(recent.key(10), summary=""), label(recent.key(15), summary=""))

    for attempt in range(2, MAX_WINDOW_ATTEMPTS + 1):
        model = FakeModel(bad)
        assert classify(model)[0] == 0
        assert [batch_windows(request) for request in model.requests] == [
            [recent.key(10), recent.key(15)]
        ]
        assert {m: outcomes(conn, recent)[m] for m in (10, 15)} == before
        assert attempts(conn, recent, (10, 15)) == [attempt, attempt]
    model = FakeModel()

    code, _, err = classify(model)

    assert code == 0, err
    assert model.requests == []
    assert missing(conn, recent, 10) == ACTIVITYWATCH
    assert blocks(conn, recent) == [(0, 15, PROJECT)]


def attempts(conn: sqlite3.Connection, history: History, at: tuple[float, ...]) -> list[int]:
    return [
        conn.execute(
            "SELECT attempts FROM classification_windows WHERE window_start = ?",
            (history.at(minute).strftime("%Y-%m-%dT%H:%M:%S.000000Z"),),
        ).fetchone()[0]
        for minute in at
    ]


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


def minutes(span: timedelta) -> float:
    return span.total_seconds() / 60


def gate_lines(since: datetime, *waits: GateWait) -> list[str]:
    return [
        f"Waiting for the startup gate after the start or wake at {formatting.when(since)}, so no"
        f" model call before {formatting.when(since + STARTUP_WAIT)} at the latest:",
        *(f"  {wait.value}" for wait in waits),
    ]


def test_right_after_a_wake_with_its_records_in_the_spool_a_run_waits_then_labels_once_drained(
    classify: Classify, conn: sqlite3.Connection, spool: Path, recent: History
) -> None:
    recent.active(0, 20)
    recent.settle(20)
    recent.moment(21, RecordKind.SLEPT)
    woke = recent.at(28)
    finished_file(spool, woke).write_text(spool_line(None, woke, RecordKind.WOKE) + "\n")
    model = LabellingModel()

    code, out, err = classify(model)

    assert code == 0, err
    assert model.requests == []
    assert outcomes(conn, recent) == {}
    assert out[1:] == gate_lines(woke, GateWait.ACTIVITYWATCH, GateWait.SPOOL)
    for path in spool.iterdir():
        path.unlink()
    recent.ingested = recent.at(29)
    recent.moment(28, RecordKind.WOKE)
    recent.settle(25)

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [recent.key(0), recent.key(5), recent.key(10), recent.key(15)]
    ]


def test_a_wake_with_no_slept_record_still_waits_while_its_woke_is_in_the_spool(
    classify: Classify, conn: sqlite3.Connection, spool: Path, recent: History
) -> None:
    recent.active(0, 20)
    recent.window_text(8)
    recent.settle(20)
    woke = recent.at(28)
    finished_file(spool, woke).write_text(spool_line(None, woke, RecordKind.WOKE) + "\n")
    model = LabellingModel()

    code, out, err = classify(model)

    assert code == 0, err
    assert model.requests == []
    assert f"  {GateWait.SPOOL.value}" in out


@pytest.mark.parametrize("ended_by", ["half-hour-after-sleep", "agent-dead"])
def test_the_spool_wait_ends_when_the_wake_never_arrives(
    classify: Classify,
    conn: sqlite3.Connection,
    db_path: Path,
    spool: Path,
    pin_now: PinNow,
    recent: History,
    ended_by: str,
) -> None:
    recent.active(0, 20)
    recent.settle(20)
    recent.moment(21, RecordKind.SLEPT)
    (spool / "open.part").write_text(spool_line(None, recent.at(22)) + "\n")
    if ended_by == "agent-dead":
        watchdog_says(db_path, (Check.CAPTURE_AGENT, recent.at(22)))
    else:
        assert classify(LabellingModel())[1][1:] == [
            "Waiting for the startup gate after a wake, so no model call before"
            f" {formatting.when(recent.at(21) + STARTUP_WAIT)} at the latest:",
            f"  {GateWait.SPOOL.value}",
        ]
        pin_now(recent.at(21) + STARTUP_WAIT)
    model = LabellingModel()

    code, _, err = classify(model)

    assert code == 0, err
    assert model.requests
    assert outcomes(conn, recent)[0] == WindowOutcome.LABELLED


@pytest.mark.parametrize(("spooled", "waits"), [("open", False), ("finished-before", True)])
def test_after_a_watchdog_start_only_files_finished_before_it_hold_a_run(
    classify: Classify,
    db_path: Path,
    spool: Path,
    recent: History,
    spooled: str,
    waits: bool,
) -> None:
    started = NOW - timedelta(minutes=5)
    recent.ingested = NOW - timedelta(minutes=1)
    recent.active(0, 20)
    recent.window_text(8)
    recent.settle(20)
    WatchdogFile.beside(db_path).write(WatchdogState(ran_at=NOW, watching_since=started))
    line = spool_line(None, recent.at(27)) + "\n"
    if spooled == "open":
        (spool / "open.part").write_text(line)
    else:
        finished_file(spool, started - timedelta(minutes=1)).write_text(line)
    model = LabellingModel()

    code, out, err = classify(model)

    assert code == 0, err
    assert (model.requests == []) is waits
    assert (out[1:] == gate_lines(started, GateWait.SPOOL)) is waits


def test_after_the_watchdog_starts_activitywatch_must_answer_before_a_run_labels(
    classify: Classify, db_path: Path, recent: History
) -> None:
    recent.active(0, 20)
    recent.settle(20)
    started = NOW - timedelta(minutes=5)
    WatchdogFile.beside(db_path).write(WatchdogState(ran_at=NOW, watching_since=started))
    model = LabellingModel()

    code, out, err = classify(model)

    assert code == 0, err
    assert model.requests == []
    assert out[1:] == gate_lines(started, GateWait.ACTIVITYWATCH)


class Status(Protocol):
    def __call__(self, *flags: str) -> list[str]: ...


@pytest.fixture
def status(run: RunCli, db_path: Path, spool: Path, classify: Classify) -> Status:
    def go(*flags: str) -> list[str]:
        code, out, err = run(
            cli_app.CODE_LOCATION,
            *STATUS,
            *flags,
            "--spool-path",
            str(spool),
            "--db-path",
            str(db_path),
            host=FakeHost(keychain=dict(KEYED_HOST)),
        )
        assert code == 0, err
        return out

    return go


@pytest.mark.parametrize(
    ("started", "held"),
    [("wake", True), ("watchdog-start", True), ("watchdog-running-a-day", False)],
)
def test_status_shows_the_startup_gate_holding_runs_exactly_when_a_run_waits_for_it(
    classify: Classify,
    status: Status,
    db_path: Path,
    recent: History,
    started: str,
    held: bool,
) -> None:
    recent.active(0, 20)
    recent.settle(20)
    since = NOW - timedelta(minutes=5)
    if started == "wake":
        recent.moment(25, RecordKind.WOKE)
    else:
        if started == "watchdog-running-a-day":
            since = NOW - timedelta(days=1)
        WatchdogFile.beside(db_path).write(WatchdogState(ran_at=NOW, watching_since=since))
    held_line = (
        "  held          after a start or wake, no model call before"
        f" {formatting.when(since + STARTUP_WAIT)} at the latest: waiting for ActivityWatch to"
        " answer"
    )

    lines = section(status(), "Classification:")
    frontier = json.loads("\n".join(status("--json")))["classification"]["frontier"]
    model = LabellingModel()
    code, out, err = classify(model)

    assert code == 0, err
    assert [line for line in lines if line.startswith("  held")] == ([held_line] if held else [])
    assert frontier["held"] == (
        {
            "since": since.astimezone(UTC).isoformat(),
            "waits": ["activitywatch"],
            "ends_by": (since + STARTUP_WAIT).astimezone(UTC).isoformat(),
        }
        if held
        else None
    )
    assert (out[1:] == gate_lines(since, GateWait.ACTIVITYWATCH)) is held
    assert (model.requests == []) is held


@pytest.mark.parametrize("agent_dead", [False, True])
def test_status_and_the_run_agree_on_the_spool_wait_by_the_watchdogs_saved_agent_finding(
    classify: Classify,
    status: Status,
    db_path: Path,
    spool: Path,
    recent: History,
    agent_dead: bool,
) -> None:
    recent.active(0, 20)
    recent.settle(20)
    recent.moment(21, RecordKind.SLEPT)
    (spool / "open.part").write_text(spool_line(None, recent.at(22)) + "\n")
    watchdog_says(db_path, *([(Check.CAPTURE_AGENT, recent.at(22))] if agent_dead else []))
    held_line = (
        "  held          after a start or wake, no model call before"
        f" {formatting.when(recent.at(21) + STARTUP_WAIT)} at the latest: waiting for the spool"
        " to drain"
    )

    lines = section(status(), "Classification:")
    model = LabellingModel()
    code, _, err = classify(model)

    assert code == 0, err
    held = not agent_dead
    assert [line for line in lines if line.startswith("  held")] == ([held_line] if held else [])
    assert (model.requests == []) is held


def test_activitywatch_silent_since_a_wake_holds_runs_for_half_an_hour_then_windows_are_marked(
    classify: Classify, conn: sqlite3.Connection, db_path: Path, pin_now: PinNow, recent: History
) -> None:
    stalled_activitywatch(recent, db_path, settled=10)
    recent.window_text(12, app="Notes")
    recent.window_text(17, app="Notes")
    recent.moment(20, RecordKind.SLEPT)
    recent.moment(25, RecordKind.WOKE)
    model = LabellingModel()

    code, out, err = classify(model)

    assert code == 0, err
    assert model.requests == []
    assert out[1:] == gate_lines(recent.at(25), GateWait.ACTIVITYWATCH)
    later = recent.at(25) + STARTUP_WAIT
    pin_now(later)
    watchdog_says(db_path, (Check.ACTIVITYWATCH, recent.at(10)), ran_at=later)

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [recent.key(0), recent.key(5), recent.key(10), recent.key(15)]
    ]
    assert [missing(conn, recent, minute) for minute in (5, 10, 15)] == [(), *[ACTIVITYWATCH] * 2]


@pytest.mark.parametrize(
    ("moved", "slept", "stalled"),
    [
        (30 - minutes(2 * STALLED_AFTER), 20, True),
        (30 - minutes(9 * STALLED_AFTER), 35 - minutes(9 * STALLED_AFTER), False),
    ],
    ids=["dead-hours-before-a-nap", "quiet-just-before-a-night"],
)
def test_the_activitywatch_stall_clock_counts_only_awake_time(
    classify: Classify,
    conn: sqlite3.Connection,
    db_path: Path,
    recent: History,
    moved: float,
    slept: float,
    stalled: bool,
) -> None:
    recent.ingested = recent.at(moved)
    recent.settle(moved, WEB_SOURCE)
    recent.moment(slept, RecordKind.SLEPT)
    recent.moment(25, RecordKind.WOKE)
    recent.ingested = recent.at(26)
    recent.active(0, 20)
    recent.settle(20, WINDOW_SOURCE, AFK_SOURCE)
    watchdog_says(db_path, (Check.ACTIVITYWATCH, recent.at(moved)))

    code, _, err = classify(LabellingModel())

    assert code == 0, err
    if stalled:
        assert set(outcomes(conn, recent)) == {0, 5, 10, 15}
        assert missing(conn, recent, 0) == (WEB_SOURCE,)
    else:
        assert outcomes(conn, recent) == {}


def test_a_night_asleep_does_not_count_toward_the_spool_stall_clock(
    classify: Classify, conn: sqlite3.Connection, spool: Path, recent: History
) -> None:
    finished_file(spool, NOW - 4 * STALLED_AFTER)
    recent.moment(31 - minutes(4 * STALLED_AFTER), RecordKind.SLEPT)
    recent.moment(-10, RecordKind.WOKE)
    recent.active(0, 20)
    recent.window_text(8)
    recent.ingested = NOW - timedelta(minutes=5)
    recent.settle(20)
    recent.settle(8, WINDOW_TEXT_SOURCE)

    code, _, err = classify(LabellingModel())

    assert code == 0, err
    assert outcomes(conn, recent) == {0: WindowOutcome.LABELLED}
    assert missing(conn, recent, 0) == ()


@pytest.mark.parametrize(
    ("since_wake", "raised"),
    [
        (STARTUP_GRACE - timedelta(minutes=1), FailedAfterStart),
        (STARTUP_GRACE + timedelta(minutes=1), ClassifyFailed),
    ],
    ids=["first-minutes", "later"],
)
def test_a_failed_call_in_the_first_minutes_after_a_wake_raises_its_own_failure(
    conn: sqlite3.Connection,
    spool: Path,
    recent: History,
    since_wake: timedelta,
    raised: type[ClassifyFailed],
) -> None:
    recent.active(0, 20)
    recent.moment(30 - minutes(since_wake), RecordKind.WOKE)
    recent.ingested = NOW
    recent.settle(20)

    model = FakeModel(*[timed_out() for _ in range(BATCH_ATTEMPTS + 1)])

    with pytest.raises(ClassifyFailed) as failed:
        settings = read_settings(spool / "missing-config.json")
        classify_once(
            conn,
            model,
            FakeHost(),
            now=NOW,
            health=SourceHealth(spool),
            horizon=settings.horizon,
            cap=settings.cap,
            text_budget=settings.text_budget,
        )

    assert failed.type is raised
    assert outcomes(conn, recent) == {}


@pytest.mark.parametrize("woke_unpaired", [False, True], ids=["reboot-after-sleep", "woke-alone"])
def test_a_sleep_ends_at_the_first_record_after_it(
    classify: Classify,
    conn: sqlite3.Connection,
    db_path: Path,
    recent: History,
    woke_unpaired: bool,
) -> None:
    dead_from = 30 - minutes(STALLED_AFTER + timedelta(hours=1))
    recent.moment(dead_from - 8 * 60, RecordKind.SLEPT)
    recent.window_text(dead_from - 60)
    recent.ingested = recent.at(dead_from)
    recent.settle(dead_from, WEB_SOURCE)
    if woke_unpaired:
        recent.moment(10, RecordKind.WOKE)
    recent.ingested = recent.at(15)
    recent.active(0, 20)
    recent.settle(20, WINDOW_SOURCE, AFK_SOURCE)
    watchdog_says(db_path, (Check.ACTIVITYWATCH, recent.at(dead_from)))

    code, _, err = classify(LabellingModel())

    assert code == 0, err
    assert set(outcomes(conn, recent)) == {0, 5, 10, 15}
    assert missing(conn, recent, 0) == (WEB_SOURCE,)


def test_a_sleep_with_nothing_stored_after_it_ends_when_the_watchdog_started(
    conn: sqlite3.Connection, recent: History
) -> None:
    recent.moment(30 - minutes(4 * STALLED_AFTER), RecordKind.SLEPT)
    start = NOW - 4 * STALLED_AFTER - STALLED_AFTER / 2

    assert awake_for(conn, start, NOW, STALLED_AFTER, NOW - STALLED_AFTER)
    assert not awake_for(conn, start, NOW, STALLED_AFTER, None)
