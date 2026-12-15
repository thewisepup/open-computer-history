from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fake_host import FakeHost
from log_records import logged

from computer_history.sources import (
    FailureStreak,
    HealthFile,
    Recovery,
    StreakAlert,
    StreakHealth,
    StreakSubject,
    notify_streak,
)

T0 = datetime(2026, 11, 19, 20, 7, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
REPEAT = timedelta(hours=1)
CHORES = StreakSubject("chores", "tries", 3, REPEAT)
BROKEN = "the kettle is broken"


class Recorder:
    def __init__(self, folder: Path) -> None:
        self.file = HealthFile.beside(folder / "history.db", "chores-health.json")
        self.notified: list[StreakAlert] = []

    def streak(self) -> FailureStreak:
        return FailureStreak(self.file, CHORES, notify=self.notified.append)

    @property
    def saved(self) -> StreakHealth:
        health, unreadable = self.file.read()
        assert unreadable is None and health is not None
        return health


@pytest.fixture
def seen(tmp_path: Path) -> Recorder:
    return Recorder(tmp_path)


def test_a_streak_notifies_at_the_threshold_then_once_per_repeat_then_once_recovered(
    seen: Recorder,
) -> None:
    streak = seen.streak()
    streak.succeeded(T0 - MINUTE)
    streak.failed(T0, BROKEN)
    streak.failed(T0 + MINUTE, BROKEN)
    assert seen.notified == []

    alerted = T0 + 2 * MINUTE
    streak.failed(alerted, BROKEN)
    assert seen.notified == [StreakAlert(CHORES, 3)]
    streak.failed(alerted + REPEAT - MINUTE, BROKEN)
    assert len(seen.notified) == 1
    streak.failed(alerted + REPEAT, BROKEN)
    assert seen.notified[-1] == StreakAlert(CHORES, 5)

    recovery = streak.succeeded(alerted + REPEAT + MINUTE)

    assert recovery == Recovery(failed_cycles=5, failing_since=T0)
    assert seen.notified[-1] == StreakAlert(CHORES, 5, ended=True)
    assert seen.saved == StreakHealth(
        alerted + REPEAT + MINUTE, last_success_at=alerted + REPEAT + MINUTE
    )


def test_a_short_streak_ends_without_any_notification(seen: Recorder, tmp_path: Path) -> None:
    streak = seen.streak()
    streak.failed(T0, BROKEN)
    streak.failed(T0 + MINUTE, BROKEN)

    assert streak.succeeded(T0 + 2 * MINUTE) == Recovery(2, T0)
    assert seen.notified == []
    assert Recorder(tmp_path / "fresh").streak().succeeded(T0) is None


def test_every_attempt_saves_the_health_with_the_error_and_the_last_success(
    seen: Recorder,
) -> None:
    streak = seen.streak()
    saved: list[StreakHealth] = []
    streak.succeeded(T0)
    saved.append(seen.saved)
    streak.failed(T0 + MINUTE, BROKEN)
    saved.append(seen.saved)
    streak.failed(T0 + 2 * MINUTE, "out of water", sources_unavailable=True)
    saved.append(seen.saved)

    assert saved == [
        StreakHealth(T0, last_success_at=T0),
        StreakHealth(T0 + MINUTE, 1, T0 + MINUTE, T0, BROKEN),
        StreakHealth(T0 + 2 * MINUTE, 2, T0 + MINUTE, T0, "out of water", None, True),
    ]


def test_a_restart_mid_streak_neither_notifies_again_early_nor_misses_the_recovery(
    seen: Recorder,
) -> None:
    first = seen.streak()
    for n in range(3):
        first.failed(T0 + n * MINUTE, BROKEN)
    assert seen.notified == [StreakAlert(CHORES, 3)]
    assert seen.saved.alerted_at == T0 + 2 * MINUTE

    restarted = seen.streak()
    restarted.failed(T0 + 3 * MINUTE, BROKEN)
    restarted.succeeded(T0 + 4 * MINUTE)

    assert seen.notified == [StreakAlert(CHORES, 3), StreakAlert(CHORES, 4, ended=True)]
    assert seen.saved.alerted_at is None


def test_a_restarted_streak_continues_the_saved_one(seen: Recorder) -> None:
    seen.file.write(StreakHealth(T0 + 3 * MINUTE, 2, T0, T0 - MINUTE, BROKEN))

    seen.streak().failed(T0 + 4 * MINUTE, BROKEN)

    assert seen.saved.consecutive_failures == 3
    assert seen.saved.failing_since == T0
    assert seen.saved.last_success_at == T0 - MINUTE
    assert len(seen.notified) == 1


def test_an_alert_names_the_streak_and_its_unit_and_never_its_error() -> None:
    assert StreakAlert(CHORES, 3).message == (
        "chores failing for 3 tries. Run `computer-history status`."
    )
    assert StreakAlert(CHORES, 3, ended=True).message == "chores recovered."


def test_an_alert_the_host_cannot_show_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    host = FakeHost(notify_error="no notification centre")

    notify_streak(host, StreakAlert(CHORES, 3))

    [warning] = logged(caplog, "notification not shown")
    assert warning["error"] == "no notification centre"


def test_an_unreadable_health_file_is_logged_and_the_streak_starts_afresh(
    seen: Recorder, caplog: pytest.LogCaptureFixture
) -> None:
    seen.file.path.write_text("not json")

    seen.streak().failed(T0, BROKEN)

    [warning] = logged(caplog, "chores health unreadable, starting afresh")
    assert "Expecting value" in str(warning["error"])
    assert warning["file"] == str(seen.file.path)
    assert seen.saved == StreakHealth(T0, 1, T0, None, BROKEN)


def test_a_health_file_that_cannot_be_saved_is_logged_and_the_streak_goes_on(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    streak = FailureStreak(HealthFile(tmp_path / "missing" / "h.json"), CHORES, notify=None)

    streak.failed(T0, BROKEN)

    [warning] = logged(caplog, "failure streak not saved")
    assert "No such file or directory" in str(warning["error"])
    assert streak.failures == 1


def test_the_health_file_round_trips_and_is_replaced_whole(tmp_path: Path) -> None:
    file = HealthFile.beside(tmp_path / "history.db", "chores-health.json")
    assert file.path == tmp_path / "chores-health.json"
    assert file.read() == (None, None)
    health = StreakHealth(T0 + MINUTE, 3, T0, T0 - MINUTE, BROKEN, T0)

    file.write(StreakHealth(T0, last_success_at=T0))
    file.write(health)

    assert file.read() == (health, None)
    assert [p.name for p in tmp_path.iterdir()] == [file.path.name]


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[" * 100_000,
        "[1, 2]",
        '{"cycle_at": "2026-11-19"}',
        '{"cycle_at": "2026-11-19T20:07:00", "consecutive_failures": 0}',
        '{"cycle_at": "2026-11-19T20:07:00+00:00", "consecutive_failures": 1,'
        ' "failing_since": "2026-11-19T20:00:00"}',
        '{"cycle_at": "2026-11-19T20:07:00+00:00", "consecutive_failures": 1,'
        ' "sources_unavailable": "yes"}',
    ],
    ids=[
        "not-json",
        "nested-past-the-parser-limit",
        "not-an-object",
        "incomplete",
        "naive-cycle",
        "naive-since",
        "unavailable-not-a-bool",
    ],
)
def test_an_unreadable_health_file_reads_as_nothing_with_why(tmp_path: Path, text: str) -> None:
    file = HealthFile(tmp_path / "chores-health.json")
    file.path.write_text(text)

    health, unreadable = file.read()

    assert health is None and unreadable


def test_a_health_file_that_is_a_folder_reads_as_nothing_with_why(tmp_path: Path) -> None:
    file = HealthFile(tmp_path / "chores-health.json")
    file.path.mkdir()

    assert file.read()[0] is None and file.read()[1]
