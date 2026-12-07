from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Protocol

import pytest
from classify_history import History
from cli_output import STATUS, PinNow, RunCli, section
from fake_host import FakeHost
from fake_model import FakeModel, LabellingModel, batch_windows, timed_out

from computer_history.classify import (
    API_KEY_ACCOUNT,
    API_KEY_SERVICES,
    CapLimit,
    ModelClient,
    SpendCap,
    read_settings,
)
from computer_history.classify.run import BATCH_ATTEMPTS
from computer_history.classify.spend import capped_until, period_start
from computer_history.cli import app as cli_app
from computer_history.cli import classify as cli_classify
from computer_history.sources.capture_spool import agent_config_path
from computer_history.store import DATABASE_NAME, INSTALL_MARKER_NAME, VERSIONS_FOLDER_NAME, Profile
from computer_history.store.classification import WindowOutcome, ledger_rows

ZONE = "America/Los_Angeles"
MORNING = datetime(2026, 11, 17, 18, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
NEXT_LOCAL_MIDNIGHT = datetime(2026, 11, 19, 8, 0, tzinfo=UTC)
NEXT_LOCAL_MONTH = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
KEY = "sk-or-v1-" + "0123456789abcdef" * 4
FIRST_BATCH = range(0, 30, 5)
SECOND_BATCH = (65, 70, 75)
DAILY_NOTICE = (
    "Classification paused: the $2.00 daily spend cap is reached. It resumes 2026-11-19 00:00."
)


class Classify(Protocol):
    def __call__(self, model: ModelClient, *, at: datetime = NOW) -> tuple[int, list[str], str]: ...


@pytest.fixture
def host() -> FakeHost:
    return FakeHost(keychain={(API_KEY_SERVICES[Profile.DEV], API_KEY_ACCOUNT): KEY})


@pytest.fixture
def classify(
    run: RunCli,
    db_path: Path,
    host: FakeHost,
    monkeypatch: pytest.MonkeyPatch,
    pin_now: PinNow,
    local_zone: Callable[[str], None],
) -> Classify:
    local_zone(ZONE)

    def go(model: ModelClient, *, at: datetime = NOW) -> tuple[int, list[str], str]:
        pin_now(at)
        monkeypatch.setattr(cli_classify, "OpenRouterClient", lambda key: model)
        return run(
            cli_app.CODE_LOCATION, "classify", "--once", "--db-path", str(db_path), host=host
        )

    return go


@pytest.fixture
def morning(conn: sqlite3.Connection) -> History:
    """Six windows for one call, unobserved time, then three more for a second call."""
    history = History(conn, MORNING)
    history.active(0, 30)
    history.active(65, 80)
    history.settle(80)
    return history


def configure(db_path: Path, classifier: object) -> None:
    agent_config_path(db_path).write_text(json.dumps({"classifier": classifier}))


def outcomes(
    conn: sqlite3.Connection, history: History, since: float = 0, until: float = 24 * 60
) -> dict[float, WindowOutcome]:
    rows = ledger_rows(conn, history.at(since), history.at(until))
    return {
        (row.start - history.start).total_seconds() / 60: row.outcome
        for row in rows
        if row.outcome is not WindowOutcome.UNOBSERVED
    }


def runs(conn: sqlite3.Connection) -> list[tuple[str, str | None, float]]:
    return [
        tuple(row)
        for row in conn.execute("SELECT status, error, cost FROM classification_runs ORDER BY id")
    ]


def calls(model: LabellingModel, history: History) -> list[list[float]]:
    return [
        [(datetime.fromisoformat(key) - history.start).total_seconds() / 60 for key in windows]
        for windows in map(batch_windows, model.requests)
    ]


def test_a_run_stops_before_the_call_that_would_cross_the_daily_cap_and_keeps_its_labels(
    classify: Classify, conn: sqlite3.Connection, morning: History, host: FakeHost, log_dir: Path
) -> None:
    morning.afk(80, 90, afk=True)
    morning.settle(90)
    model = LabellingModel(cost=1.5)

    code, out, err = classify(model)

    assert code == 0, err
    assert calls(model, morning) == [list(FIRST_BATCH)]
    assert outcomes(conn, morning) == {
        **dict.fromkeys(FIRST_BATCH, WindowOutcome.LABELLED),
        **dict.fromkeys(SECOND_BATCH, WindowOutcome.CAPPED),
        80: WindowOutcome.AFK,
        85: WindowOutcome.AFK,
    }
    assert out[-1] == (
        "  capped: the daily spend cap is reached until 2026-11-19 00:00; 3 windows left for then"
    )
    assert runs(conn) == [("capped", "daily", 1.5)]
    assert host.notifications == [DAILY_NOTICE]
    [record] = [
        json.loads(line)
        for path in log_dir.iterdir()
        for line in path.read_text().splitlines()
        if "classification run" in line
    ]
    assert (record["level"], record["outcome"], record["capped"], record["cost_usd"]) == (
        "info",
        "capped",
        3,
        1.5,
    )


def test_a_capped_day_lasts_until_local_midnight_and_a_cap_on_the_next_day_notifies_again(
    classify: Classify, conn: sqlite3.Connection, morning: History, host: FakeHost
) -> None:
    classify(LabellingModel(cost=1.5))
    model = LabellingModel(cost=1.9)

    later_that_day = classify(model, at=NOW + timedelta(hours=1))[1]
    classify(model, at=NEXT_LOCAL_MIDNIGHT - timedelta(minutes=1))

    assert later_that_day[-1] == "  capped: the daily spend cap is reached until 2026-11-19 00:00"
    assert model.requests == []
    assert runs(conn) == [("capped", "daily", 1.5)]
    assert host.notifications == [DAILY_NOTICE]
    assert classify(model, at=NEXT_LOCAL_MIDNIGHT)[0] == 0
    assert calls(model, morning) == [list(SECOND_BATCH)]
    assert set(outcomes(conn, morning).values()) == {WindowOutcome.LABELLED}

    next_morning = (NEXT_LOCAL_MIDNIGHT + timedelta(hours=9) - MORNING).total_seconds() / 60
    morning.active(next_morning, next_morning + 10)
    morning.settle(next_morning + 10)
    code, _, err = classify(model, at=morning.at(next_morning + 60))

    assert code == 0, err
    assert len(model.requests) == 1
    assert outcomes(conn, morning, next_morning, next_morning + 60) == {
        next_morning: WindowOutcome.CAPPED,
        next_morning + 5: WindowOutcome.CAPPED,
    }
    assert host.notifications == [
        DAILY_NOTICE,
        DAILY_NOTICE.replace("2026-11-19", "2026-11-20"),
    ]


def test_a_capped_month_lasts_until_the_first_local_midnight_of_the_next(
    classify: Classify, conn: sqlite3.Connection, morning: History, host: FakeHost, db_path: Path
) -> None:
    configure(db_path, {"monthly_cap_usd": 1})
    model = LabellingModel(cost=0.9)

    code, out, err = classify(model)
    classify(model, at=NEXT_LOCAL_MIDNIGHT)
    classify(model, at=NEXT_LOCAL_MONTH - timedelta(hours=1))

    assert code == 0, err
    assert out[-1] == (
        "  capped: the monthly spend cap is reached until 2026-12-01 00:00; 3 windows left for then"
    )
    assert calls(model, morning) == [list(FIRST_BATCH)]
    assert host.notifications == [
        "Classification paused: the $1.00 monthly spend cap is reached."
        " It resumes 2026-12-01 00:00."
    ]
    assert classify(model, at=NEXT_LOCAL_MONTH)[0] == 0
    assert calls(model, morning)[1:] == [list(SECOND_BATCH)]


def test_capped_windows_past_the_horizon_when_the_cap_resets_are_left_still_to_do(
    classify: Classify, conn: sqlite3.Connection, morning: History, db_path: Path
) -> None:
    configure(db_path, {"monthly_cap_usd": 1, "horizon_days": 2})
    model = LabellingModel(cost=0.9)
    classify(model)

    classify(model, at=NEXT_LOCAL_MONTH)

    assert calls(model, morning) == [list(FIRST_BATCH)]
    assert outcomes(conn, morning) == dict.fromkeys(FIRST_BATCH, WindowOutcome.LABELLED)


def test_a_call_that_fails_without_reporting_its_cost_counts_its_estimate(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    code, _, _ = classify(FakeModel(*[timed_out() for _ in range(BATCH_ATTEMPTS + 1)]))

    assert code == 1
    retries_then_first_split = BATCH_ATTEMPTS * 6 * 0.01 + 0.01
    assert runs(conn) == [("failed", "ModelTimeout", pytest.approx(retries_then_first_split))]


def test_a_bad_cap_in_the_config_falls_back_to_the_default_and_is_reported(
    classify: Classify, conn: sqlite3.Connection, morning: History, db_path: Path
) -> None:
    configure(db_path, {"daily_cap_usd": "lots"})

    code, out, err = classify(LabellingModel(cost=1.5))

    assert code == 0, err
    assert runs(conn) == [("capped", "daily", 1.5)]
    assert out[-1] == (
        "  config problem: classifier.daily_cap_usd must be a number from 0 to 100, using 2"
    )


def test_the_configured_horizon_decides_how_far_back_a_run_takes_windows(
    classify: Classify, conn: sqlite3.Connection, db_path: Path
) -> None:
    configure(db_path, {"horizon_days": 2})
    old = History(conn, NOW - timedelta(days=3))
    old.active(0, 5)
    old.active(2 * 24 * 60, 2 * 24 * 60 + 5)
    old.settle(2 * 24 * 60 + 5)
    model = LabellingModel()

    assert classify(model)[0] == 0
    assert calls(model, old) == [[2 * 24 * 60]]


def test_status_shows_spend_today_and_this_month_and_until_when_classification_is_capped(
    classify: Classify, morning: History, run: RunCli, db_path: Path, host: FakeHost
) -> None:
    classify(LabellingModel(cost=1.5))

    code, out, err = run(cli_app.CODE_LOCATION, *STATUS, "--db-path", str(db_path), host=host)

    assert code == 0, err
    assert spend_lines(out) == [
        "  spend         $1.50 today of $2.00, $1.50 this month of $20.00",
        "  capped until  2026-11-19 00:00 (in 20h): the daily spend cap is reached",
    ]


def test_status_stops_saying_capped_once_the_cap_is_raised(
    classify: Classify, morning: History, run: RunCli, db_path: Path, host: FakeHost
) -> None:
    classify(LabellingModel(cost=1.5))
    configure(db_path, {"daily_cap_usd": 5})

    code, out, err = run(cli_app.CODE_LOCATION, *STATUS, "--db-path", str(db_path), host=host)

    assert code == 0, err
    assert spend_lines(out) == ["  spend         $1.50 today of $5.00, $1.50 this month of $20.00"]


def spend_lines(out: list[str]) -> list[str]:
    return [
        line for line in section(out, "Classification:") if line.startswith(("  spend", "  capped"))
    ]


def installed_stable(live: Path) -> Path:
    folder = live / VERSIONS_FOLDER_NAME / "1a2b3c4"
    code = folder / "venv" / "lib" / "python3.12" / "site-packages" / "computer_history"
    code.mkdir(parents=True)
    (folder / INSTALL_MARKER_NAME).write_text("")
    return code


def test_dev_and_stable_each_read_the_config_beside_their_own_database(
    run: RunCli, live: Path, dev: Path, checkout: Path
) -> None:
    dev.mkdir(parents=True)
    configure(live / DATABASE_NAME, {"daily_cap_usd": 200})
    configure(dev / DATABASE_NAME, {"daily_cap_usd": 3})

    stable_out = run(installed_stable(live), *STATUS, host=FakeHost())[1]
    dev_out = run(checkout, *STATUS, host=FakeHost())[1]

    assert section(stable_out, "Classification:")[1:] == [
        "  config problem: classifier.daily_cap_usd must be a number from 0 to 100, using 2"
    ]
    assert section(dev_out, "Classification:")[1:] == []


def test_settings_default_without_a_config_file(tmp_path: Path) -> None:
    settings = read_settings(tmp_path / "agent-config.json")

    assert (settings.cap, settings.horizon, settings.problems) == (
        SpendCap(2.0, 20.0),
        timedelta(days=14),
        (),
    )


def test_settings_take_every_good_value_from_the_classifier_section(tmp_path: Path) -> None:
    config = tmp_path / "agent-config.json"
    config.write_text(
        json.dumps(
            {
                "watchdog": {"backend_minutes": 15},
                "classifier": {
                    "daily_cap_usd": 0,
                    "monthly_cap_usd": 7.5,
                    "horizon_days": 30,
                    "text_budget_tokens": 4000.0,
                },
            }
        )
    )

    settings = read_settings(config)

    assert (settings.cap, settings.horizon, settings.text_budget, settings.problems) == (
        SpendCap(0.0, 7.5),
        timedelta(days=30),
        4000,
        (),
    )


@pytest.mark.parametrize(
    ("classifier", "problem"),
    [
        (
            {"daily_cap_usd": -1},
            "classifier.daily_cap_usd must be a number from 0 to 100, using 2",
        ),
        (
            {"monthly_cap_usd": True},
            "classifier.monthly_cap_usd must be a number from 0 to 1000, using 20",
        ),
        (
            {"horizon_days": 7.5},
            "classifier.horizon_days must be a whole number from 1 to 365, using 14",
        ),
        (
            {"horizon_days": None},
            "classifier.horizon_days must be a whole number from 1 to 365, using 14",
        ),
        (
            {"horizon_days": 10**400},
            "classifier.horizon_days must be a whole number from 1 to 365, using 14",
        ),
        (
            {"text_budget_tokens": 8001},
            "classifier.text_budget_tokens must be a whole number from 0 to 8000, using 2000",
        ),
        ({"capp": 5}, 'unknown key "classifier.capp" ignored'),
        ([20, 2], "classifier must be an object, using the defaults"),
    ],
    ids=[
        "negative",
        "boolean",
        "fraction",
        "null",
        "huge",
        "text-budget-too-big",
        "unknown-key",
        "not-an-object",
    ],
)
def test_a_bad_setting_falls_back_to_its_default_and_says_why(
    tmp_path: Path, classifier: object, problem: str
) -> None:
    config = tmp_path / "agent-config.json"
    config.write_text(json.dumps({"classifier": classifier}))

    settings = read_settings(config)

    assert settings == replace(read_settings(tmp_path / "missing.json"), problems=(problem,))


@pytest.mark.parametrize(
    ("limit", "at", "start", "until"),
    [
        (CapLimit.DAILY, "2026-10-31T23:30", "2026-10-31T00:00-07:00", "2026-11-01T00:00-07:00"),
        (CapLimit.DAILY, "2026-11-01T12:00", "2026-11-01T00:00-07:00", "2026-11-02T00:00-08:00"),
        (CapLimit.MONTHLY, "2026-12-31T23:59", "2026-12-01T00:00-08:00", "2027-01-01T00:00-08:00"),
        (CapLimit.MONTHLY, "2026-03-20T09:00", "2026-03-01T00:00-08:00", "2026-04-01T00:00-07:00"),
    ],
    ids=["day-before-dst-ends", "day-dst-ends", "year-end", "month-dst-starts"],
)
def test_a_capped_day_or_month_runs_between_local_midnights_across_clock_changes(
    local_zone: Callable[[str], None], limit: CapLimit, at: str, start: str, until: str
) -> None:
    local_zone(ZONE)
    instant = datetime.fromisoformat(at).astimezone()

    assert period_start(limit, instant) == datetime.fromisoformat(start)
    assert capped_until(limit, instant) == datetime.fromisoformat(until)
