from __future__ import annotations

import json
import logging
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cli_output import UNREACHABLE_AW, RunCli, ingest_line, live_check, status_out
from fake_host import FakeHost
from log_records import logged

from computer_history.cli import formatting as cli_formatting
from computer_history.cli import ingest as cli_ingest
from computer_history.host import ALERT_REPEAT
from computer_history.logs import LOG_FILE_NAME, configure
from computer_history.sources import (
    ALERT_AFTER_FAILURES,
    INGEST_STREAK,
    CycleReporter,
    CycleSummary,
    FailureKind,
    FailureStreak,
    IngestOutcome,
    Recovery,
    StreakAlert,
    StreakHealth,
    StreamFailure,
    count_cycle,
    failure_of,
    ingest_health_file,
    ingest_streak,
    runner,
)
from computer_history.watchdog import Check

T0 = datetime(2026, 11, 19, 20, 7, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
NO_TABLE = "no such table: ingest_progress"
UNREACHABLE = "http://127.0.0.1:9"


def ok(at: datetime) -> CycleSummary:
    return CycleSummary(at, {"aw-afk": IngestOutcome(1, 0, 1, at)}, duration_s=0.25)


def failed(at: datetime, error: str = NO_TABLE) -> CycleSummary:
    return CycleSummary(at, {}, (StreamFailure("aw-afk", error, FailureKind.DATABASE_BUSY),))


class Recorder:
    def __init__(self, folder: Path) -> None:
        self.db = folder / "history.db"
        self.notified: list[StreakAlert] = []

    def streak(self) -> FailureStreak:
        return ingest_streak(self.db, self.notified.append)

    @property
    def saved(self) -> StreakHealth:
        health, unreadable = ingest_health_file(self.db).read()
        assert unreadable is None and health is not None
        return health


@pytest.fixture
def seen(tmp_path: Path) -> Recorder:
    return Recorder(tmp_path)


def test_ingest_health_sits_beside_the_database(tmp_path: Path) -> None:
    assert ingest_health_file(tmp_path / "history.db").path == tmp_path / "ingest-health.json"


def test_a_cycle_counts_ok_or_failed_with_each_streams_error(seen: Recorder) -> None:
    streak = seen.streak()
    saved: list[StreakHealth] = []
    two = (
        StreamFailure("aw-afk", NO_TABLE, FailureKind.DATABASE_BUSY),
        StreamFailure(None, "database is locked", FailureKind.DATABASE),
    )
    for cycle in (ok(T0), failed(T0 + MINUTE), CycleSummary(T0 + 2 * MINUTE, {}, two)):
        count_cycle(streak, cycle)
        saved.append(seen.saved)

    assert saved == [
        StreakHealth(T0, last_success_at=T0),
        StreakHealth(T0 + MINUTE, 1, T0 + MINUTE, T0, f"aw-afk: {NO_TABLE}"),
        StreakHealth(
            T0 + 2 * MINUTE, 2, T0 + MINUTE, T0, f"aw-afk: {NO_TABLE}; database is locked"
        ),
    ]
    assert count_cycle(streak, ok(T0 + 3 * MINUTE)) == Recovery(2, T0 + MINUTE)


def test_a_cycle_whose_every_failure_is_an_unavailable_source_says_so(seen: Recorder) -> None:
    streak = seen.streak()
    down = StreamFailure("aw-afk", "connection refused", FailureKind.SOURCE)
    busy = StreamFailure("aw-window", NO_TABLE, FailureKind.DATABASE_BUSY)

    count_cycle(streak, CycleSummary(T0, {}, (down,)))
    assert seen.saved.sources_unavailable
    count_cycle(streak, CycleSummary(T0 + MINUTE, {}, (down, busy)))
    assert not seen.saved.sources_unavailable


def test_the_ingest_streak_alerts_after_five_cycles_naming_ingest(seen: Recorder) -> None:
    streak = seen.streak()
    for n in range(ALERT_AFTER_FAILURES):
        count_cycle(streak, failed(T0 + n * MINUTE))

    assert seen.notified == [StreakAlert(INGEST_STREAK, ALERT_AFTER_FAILURES)]
    assert seen.notified[0].message == (
        "ingest failing for 5 cycles. Run `computer-history status`."
    )
    assert INGEST_STREAK.repeat == ALERT_REPEAT


def test_a_watch_loops_failure_streak_notifies_through_the_host(
    run: RunCli, checkout: Path, db_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cycles = [ALERT_AFTER_FAILURES]

    def next_cycle(_: float) -> None:
        cycles[0] -= 1
        if cycles[0] <= 0:
            raise KeyboardInterrupt

    monkeypatch.setattr(runner.time, "sleep", next_cycle)
    host = FakeHost()

    code, _, err = run(
        checkout, "ingest", "--watch", "--db-path", str(db_path), *UNREACHABLE_AW, host=host
    )

    assert code == 0, err
    assert host.notifications == [StreakAlert(INGEST_STREAK, ALERT_AFTER_FAILURES).message]


def test_the_cycle_record_counts_every_stream_and_times_the_cycle(
    seen: Recorder, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)

    CycleReporter(cli_ingest.cycle_line, streak=seen.streak())(ok(T0), 59.7)

    [record] = logged(caplog, "cycle ok: aw-afk +1 (0 dup, 1 held)")
    assert record["levelno"] == logging.INFO
    assert record["duration_ms"] == 250
    assert record["streams"] == {
        "aw-afk": {"inserted": 1, "skipped": 0, "held_back": 1, "rejected": 0}
    }


def failing(at: datetime, error: str = NO_TABLE) -> CycleSummary:
    try:
        raise sqlite3.OperationalError(error)
    except sqlite3.OperationalError as exc:
        return CycleSummary(at, {}, (failure_of("aw-afk", exc),))


def failure_records(
    caplog: pytest.LogCaptureFixture, error: str = NO_TABLE
) -> list[dict[str, object]]:
    return logged(caplog, f"cycle failed: ingest failed on aw-afk: database error: {error}")


def test_failed_cycles_are_errors_with_their_retry_delay_and_a_traceback_only_on_the_first(
    seen: Recorder, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    report = CycleReporter(cli_ingest.cycle_line, streak=seen.streak())

    for n, delay in enumerate([60.0, 44.6, 0.2]):
        report(failing(T0 + n * MINUTE), delay)
    report(ok(T0 + 3 * MINUTE), 60.0)

    errors = failure_records(caplog)
    assert [r["levelno"] for r in errors] == [logging.ERROR] * 3
    assert [r["streak"] for r in errors] == [1, 2, 3]
    assert [r["retry_s"] for r in errors] == [60, 45, 0]
    assert [r["exc_info"] is not None for r in errors] == [True, False, False]
    assert errors[0]["failures"] == [{"stream": "aw-afk", "kind": "database", "error": NO_TABLE}]
    [recovered] = logged(caplog, "ingest recovered")
    assert (recovered["failed_cycles"], recovered["failing_since"]) == (3, T0.isoformat())


def test_each_new_cause_in_a_streak_and_a_restart_get_a_traceback(
    seen: Recorder, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    report = CycleReporter(cli_ingest.cycle_line, streak=seen.streak())
    report(failing(T0), 60.0)
    report(failing(T0 + MINUTE, "database is locked"), 60.0)
    report(failing(T0 + 2 * MINUTE), 60.0)
    restarted = CycleReporter(cli_ingest.cycle_line, streak=seen.streak())
    restarted(failing(T0 + 3 * MINUTE), 60.0)
    restarted(ok(T0 + 4 * MINUTE), 60.0)
    restarted(failing(T0 + 5 * MINUTE), 60.0)

    traced = [(r["streak"], r["exc_info"] is not None) for r in failure_records(caplog)]
    assert traced == [(1, True), (3, False), (4, True), (1, True)]
    [locked] = failure_records(caplog, "database is locked")
    assert locked["exc_info"] is not None


def test_a_one_shot_cycle_record_stays_off_stderr_but_reaches_the_log_file(
    log_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    configure("ingest", level=None, long_running=False, log_dir=log_dir)

    CycleReporter(cli_ingest.cycle_line, shown=True)(failing(T0))

    assert capsys.readouterr().err == ""
    [written] = [json.loads(line) for line in (log_dir / LOG_FILE_NAME).read_text().splitlines()]
    assert written["level"] == "error" and "shown" not in written


def test_status_reports_a_failing_ingest_first(
    db_path: Path, run: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest_health_file(db_path).write(
        StreakHealth(T0 + 1070 * MINUTE, 1071, T0, T0 - MINUTE, f"aw-afk: {NO_TABLE}"),
    )

    monkeypatch.setattr(cli_formatting, "utc_now", lambda: T0 + 1071 * MINUTE)
    lines = status_out(run, "--db-path", str(db_path), "--aw-url", UNREACHABLE).splitlines()

    assert lines[0].startswith("!! ingest is FAILING since ")
    assert lines[0].endswith(f"(1,071 cycles): aw-afk: {NO_TABLE}")
    ingest = ingest_line(lines)
    assert "FAILING since" in ingest and "last cycle" in ingest
    assert "FAILING: running, but its cycles fail" in live_check(lines, Check.BACKEND)
    assert any(line.startswith("  last success  ") for line in lines)


def test_status_without_a_watcher_says_so(
    db_path: Path, run: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli_formatting, "utc_now", lambda: T0)
    lines = status_out(run, "--db-path", str(db_path), "--aw-url", UNREACHABLE).splitlines()

    assert "Ingest:        no `ingest --watch` has reported yet" in lines
