"""classify-backfill over time older than the horizon, its --retry-failed, and the "needs you"
items status shows and the hourly run notifies once."""

from __future__ import annotations

import io
import json
import sqlite3
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from classify_history import History
from cli_output import STATUS, PinNow, RunCli, section
from fake_host import FakeHost
from fake_model import FakeModel, LabellingModel, batch_windows, timed_out

from computer_history.classify import (
    API_KEY_ACCOUNT,
    API_KEY_SERVICES,
    NEEDS_YOU_FILE_NAME,
    ModelClient,
    classify_health_file,
    holding_run_lock,
)
from computer_history.classify import run_lock as classify_run_lock
from computer_history.classify.run import BATCH_ATTEMPTS
from computer_history.cli import app as cli_app
from computer_history.cli import classify as cli_classify
from computer_history.cli import classify_backfill as cli_classify_backfill
from computer_history.sources.capture_spool import agent_config_path
from computer_history.store import Profile
from computer_history.store.classification import (
    RunStatus,
    RunTotals,
    WindowOutcome,
    finish_run,
    ledger_rows,
    start_run,
)

ZONE = "America/Los_Angeles"
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
OLD_DAY = datetime(2026, 10, 20, 18, 0, tzinfo=UTC)
DAY = 24 * 60
BATCH = range(0, 30, 5)
KEY = "sk-or-v1-" + "0123456789abcdef" * 4
RANGE = ("--from", "2026-10-20", "--to", "2026-10-22")
PLAN = [
    "Backfill 2026-10-20 11:00 to 2026-10-22 00:00: 444 windows (1d 13h) still to do",
    "  estimated cost: at most $4.44, since AFK and empty windows need no model call",
    "  counts against the spend cap: $0.00 spent today, $0.00 this month; the newest"
    " windows go first and the run stops where the cap would be crossed",
]
CAP_TOO_LOW = (
    "the monthly spend cap was hit in 2 of the last 3 months (2026-09, 2026-11); raise"
    " classifier.monthly_cap_usd (now $20.00) in the config file"
)

Cli = Callable[..., tuple[int, list[str], str]]


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


@pytest.fixture
def host() -> FakeHost:
    return FakeHost(keychain={(API_KEY_SERVICES[Profile.DEV], API_KEY_ACCOUNT): KEY})


@pytest.fixture
def cli(
    run: RunCli,
    db_path: Path,
    host: FakeHost,
    monkeypatch: pytest.MonkeyPatch,
    pin_now: PinNow,
    local_zone: Callable[[str], None],
) -> Cli:
    """The CLI on the test database at NOW in ZONE, any model call answered by the model given
    and any question by the answer given, typed on a terminal unless it is None."""
    local_zone(ZONE)
    pin_now(NOW)

    def go(
        *argv: str, model: ModelClient | None = None, answer: str | None = ""
    ) -> tuple[int, list[str], str]:
        if model is not None:
            monkeypatch.setattr(cli_classify, "OpenRouterClient", lambda key: model)
            monkeypatch.setattr(cli_classify_backfill, "OpenRouterClient", lambda key: model)
        stdin = io.StringIO("") if answer is None else Terminal(answer)
        monkeypatch.setattr("sys.stdin", stdin)
        return run(cli_app.CODE_LOCATION, *argv, "--db-path", str(db_path), host=host)

    return go


@pytest.fixture
def old_days(conn: sqlite3.Connection) -> History:
    """Half an hour of work on each of two days a month ago, settled up to now."""
    history = History(conn, OLD_DAY)
    history.active(0, 30)
    history.active(DAY, DAY + 30)
    history.settle((NOW - OLD_DAY).total_seconds() / 60)
    return history


def backfill_command(db_path: Path) -> str:
    return (
        f"computer-history classify-backfill --db-path {db_path}"
        " --from 2026-10-20T11:00-07:00 --to 2026-11-04T04:00-08:00"
    )


def unlabelled(db_path: Path) -> str:
    return (
        "4,248 windows before 2026-11-04 04:00 are unlabelled, past the horizon; at most $42.48"
        f" to label with `{backfill_command(db_path)}`"
    )


def outcomes(conn: sqlite3.Connection, history: History) -> dict[float, WindowOutcome]:
    rows = ledger_rows(conn, history.at(-DAY), history.at(3 * DAY))
    return {
        (row.start - history.start).total_seconds() / 60: row.outcome
        for row in rows
        if row.outcome is not WindowOutcome.UNOBSERVED
    }


def runs(conn: sqlite3.Connection) -> list[tuple[str, str | None]]:
    return [tuple(row) for row in conn.execute("SELECT status, error FROM classification_runs")]


def configure(db_path: Path, classifier: object) -> None:
    agent_config_path(db_path).write_text(json.dumps({"classifier": classifier}))


def test_backfill_prints_the_range_its_windows_and_cost_and_does_nothing_on_no(
    cli: Cli, conn: sqlite3.Connection, old_days: History
) -> None:
    model = LabellingModel()

    code, out, err = cli("classify-backfill", *RANGE, model=model, answer="n\n")

    assert code == 0, err
    assert out[1:] == [*PLAN, "Label them? [y/N] Nothing labelled."]
    assert model.requests == []
    assert outcomes(conn, old_days) == {}
    assert runs(conn) == []


def test_backfill_with_no_terminal_to_answer_on_does_nothing(
    cli: Cli, conn: sqlite3.Connection, old_days: History
) -> None:
    code, out, _ = cli("classify-backfill", *RANGE, model=LabellingModel(), answer=None)

    assert code == 0
    assert out[-2:] == [
        "Label them? [y/N] no terminal to answer on, so no (--yes goes ahead)",
        "Nothing labelled.",
    ]
    assert runs(conn) == []


def test_backfill_on_yes_labels_the_range_newest_first_and_stops_at_the_cap(
    cli: Cli, conn: sqlite3.Connection, old_days: History, host: FakeHost
) -> None:
    model = LabellingModel(cost=1.5)

    code, out, err = cli("classify-backfill", *RANGE, model=model, answer="y\n")

    assert code == 0, err
    newest_day = [old_days.key(DAY + minute) for minute in BATCH]
    assert [batch_windows(request) for request in model.requests] == [newest_day]
    assert outcomes(conn, old_days) == {
        **{DAY + minute: WindowOutcome.LABELLED for minute in BATCH},
        **dict.fromkeys(BATCH, WindowOutcome.CAPPED),
    }
    assert runs(conn) == [("capped", "daily")]
    assert out[-1] == (
        "  capped: the daily spend cap is reached until 2026-11-19 00:00; 6 windows left for then"
    )
    assert host.notifications == [
        "Classification paused: the $2.00 daily spend cap is reached. It resumes 2026-11-19 00:00."
    ]


def test_backfill_with_yes_labels_the_whole_range_without_asking(
    cli: Cli, conn: sqlite3.Connection, old_days: History
) -> None:
    code, out, err = cli("classify-backfill", *RANGE, "--yes", model=LabellingModel(), answer=None)

    assert code == 0, err
    assert set(outcomes(conn, old_days).values()) == {WindowOutcome.LABELLED}
    assert out[4].startswith("Classified 444 windows from 2026-10-20 11:00 to")
    assert cli("classify-backfill", *RANGE)[1][1:] == [
        "Nothing to backfill: every window from 2026-10-20 11:00 to 2026-10-22 00:00 is decided."
    ]


def test_a_failed_backfill_says_the_rest_waits_for_another_backfill(
    cli: Cli, conn: sqlite3.Connection, old_days: History
) -> None:
    model = FakeModel(*[timed_out() for _ in range(BATCH_ATTEMPTS + 1)])

    code, _, err = cli("classify-backfill", *RANGE, "--yes", model=model)

    assert code == 1
    assert err.splitlines()[-1] == (
        "classify-backfill failed: a model call failed (ModelTimeout); 282 of 444 windows decided,"
        " the rest still to do, for classify-backfill again"
    )


def test_backfill_before_history_begins_says_there_is_none(
    cli: Cli, conn: sqlite3.Connection, old_days: History
) -> None:
    code, out, _ = cli("classify-backfill", "--from", "2026-09-01", "--to", "2026-10-01")

    assert code == 0
    assert out[1:] == ["Nothing to backfill: no history from 2026-09-01 00:00 to 2026-10-01 00:00."]


def test_backfill_asks_nothing_while_the_cap_holds(
    cli: Cli, conn: sqlite3.Connection, old_days: History, db_path: Path
) -> None:
    configure(db_path, {"daily_cap_usd": 0})

    code, out, _ = cli("classify-backfill", *RANGE, model=LabellingModel(), answer="y\n")

    assert code == 0
    assert out[-1] == (
        "  capped: the daily spend cap is reached until 2026-11-19 00:00, so nothing can be"
        " labelled before then"
    )
    assert runs(conn) == []


@pytest.mark.parametrize(
    ("argv", "error"),
    [
        (
            ("--from", "2026-10-20", "--to", "2026-11-10"),
            "classify-backfill failed: the range must end by 2026-11-04 04:00, where the 14-day"
            " horizon the hourly run labels begins",
        ),
        (
            ("--from", "2026-10-22", "--to", "2026-10-20"),
            "classify-backfill failed: --from must be at least one 5-minute window before --to",
        ),
    ],
)
def test_backfill_refuses_a_range_inside_the_horizon_or_backwards(
    cli: Cli, conn: sqlite3.Connection, old_days: History, argv: tuple[str, ...], error: str
) -> None:
    code, _, err = cli("classify-backfill", *argv, model=LabellingModel(), answer="y\n")

    assert code == 1
    assert err.splitlines()[-1] == error
    assert runs(conn) == []


def test_backfill_wants_a_range_or_retry_failed_but_not_both(cli: Cli, old_days: History) -> None:
    with pytest.raises(SystemExit):
        cli("classify-backfill", "--from", "2026-10-20")
    with pytest.raises(SystemExit):
        cli("classify-backfill", "--retry-failed", *RANGE)


def test_the_hourly_run_skips_at_once_while_a_backfill_holds_the_lock(
    cli: Cli,
    conn: sqlite3.Connection,
    old_days: History,
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(classify_run_lock, "RUN_LOCK_WAIT_SECONDS", 0)
    with holding_run_lock(db_path, backfill=True):
        code, out, err = cli("classify", "--once", model=LabellingModel())

    assert code == 0, err
    assert out[1:] == [
        "Skipped: a classify-backfill run holds the run lock; the next hourly run takes what it"
        " leaves."
    ]
    assert classify_health_file(db_path).read() == (None, None)
    assert cli("classify", "--once", model=LabellingModel())[1][1].startswith("Classified")


def failed_windows(conn: sqlite3.Connection, history: History) -> None:
    run_id = start_run(
        conn,
        started_at=NOW - timedelta(hours=1),
        range_start=history.at(0),
        range_end=history.at(10),
        model="m",
        digest_version=1,
    )
    for minute, attempts in ((0, 3), (5, 1)):
        conn.execute(
            "INSERT INTO classification_windows (window_start, run_id, outcome, attempts)"
            " VALUES (?, ?, 'failed', ?)",
            (history.at(minute).strftime("%Y-%m-%dT%H:%M:%S.000000Z"), run_id, attempts),
        )


@pytest.fixture
def morning(conn: sqlite3.Connection) -> History:
    history = History(conn, NOW - timedelta(hours=18))
    history.active(0, 10)
    history.settle(10)
    return history


def test_retry_failed_asks_then_clears_failed_windows_and_the_next_run_retries_them(
    cli: Cli, conn: sqlite3.Connection, morning: History
) -> None:
    failed_windows(conn, morning)

    code, out, err = cli("classify-backfill", "--retry-failed", answer="y\n")

    assert code == 0, err
    assert out[1:] == [
        "Retry 2 failed windows: at most $0.02 more against the spend cap when runs ask again",
        "Clear them? [y/N] Cleared 2 failed windows: the next `classify --once` tries those"
        " inside the horizon again, `classify-backfill` those before it.",
    ]
    assert cli("classify-backfill", "--retry-failed")[1][1:] == ["No failed windows to retry."]
    model = LabellingModel()
    assert cli("classify", "--once", model=model)[0] == 0
    assert [batch_windows(request) for request in model.requests] == [
        [morning.key(0), morning.key(5)]
    ]
    assert set(outcomes(conn, morning).values()) == {WindowOutcome.LABELLED}


@pytest.mark.parametrize("answer", ["n\n", None])
def test_retry_failed_clears_nothing_unless_told_yes(
    cli: Cli, conn: sqlite3.Connection, morning: History, answer: str | None
) -> None:
    failed_windows(conn, morning)

    code, out, _ = cli("classify-backfill", "--retry-failed", answer=answer)

    assert code == 0
    assert out[-1].endswith("Nothing cleared.")
    assert set(outcomes(conn, morning).values()) == {WindowOutcome.FAILED}


def status(cli: Cli) -> list[str]:
    code, out, err = cli(*STATUS)
    assert code == 0, err
    return [line for line in section(out, "Classification:") if "Needs you" in line]


def test_unlabelled_time_past_the_horizon_needs_you_until_backfilled_and_notifies_once(
    cli: Cli, conn: sqlite3.Connection, old_days: History, host: FakeHost, db_path: Path
) -> None:
    assert status(cli) == [f"  Needs you     {unlabelled(db_path)}"]

    for _ in range(2):
        assert cli("classify", "--once", model=LabellingModel())[0] == 0

    assert host.notifications == [f"Classification needs you: {unlabelled(db_path)}"]
    backfill = backfill_command(db_path).removeprefix("computer-history ").split()
    code, _, err = cli(*backfill, model=LabellingModel(), answer="y\n")
    assert code == 0, err
    assert status(cli) == []
    assert cli("classify", "--once", model=LabellingModel())[0] == 0
    assert json.loads((db_path.parent / NEEDS_YOU_FILE_NAME).read_text()) == {"notified": []}


def test_a_failed_hourly_run_still_notifies_what_needs_you(
    cli: Cli, old_days: History, host: FakeHost, db_path: Path
) -> None:
    minute = (NOW - timedelta(hours=18) - OLD_DAY).total_seconds() / 60
    old_days.active(minute, minute + 10)
    model = FakeModel(*[timed_out() for _ in range(BATCH_ATTEMPTS + 1)])

    assert cli("classify", "--once", model=model)[0] == 1

    assert host.notifications == [f"Classification needs you: {unlabelled(db_path)}"]


def test_a_needs_you_notification_not_shown_is_tried_again_next_run(
    cli: Cli, old_days: History, host: FakeHost, db_path: Path
) -> None:
    host.notify_error = "notifications are off"
    assert cli("classify", "--once", model=LabellingModel())[0] == 0
    host.notify_error = None

    assert cli("classify", "--once", model=LabellingModel())[0] == 0

    assert host.notifications == [f"Classification needs you: {unlabelled(db_path)}"]


def capped_run(conn: sqlite3.Connection, started_at: datetime) -> None:
    run_id = start_run(
        conn,
        started_at=started_at,
        range_start=started_at,
        range_end=started_at,
        model="m",
        digest_version=1,
    )
    finish_run(
        conn,
        run_id,
        finished_at=started_at,
        status=RunStatus.CAPPED,
        totals=RunTotals(Counter(), 0, 0, 0.0),
        error="monthly",
    )


def test_the_monthly_cap_hit_in_two_of_the_last_three_months_needs_you_and_notifies_once(
    cli: Cli, conn: sqlite3.Connection, host: FakeHost, morning: History, db_path: Path
) -> None:
    capped_run(conn, datetime(2026, 9, 1, 8, 0, tzinfo=UTC))
    capped_run(conn, datetime(2026, 11, 10, 8, 0, tzinfo=UTC))

    assert status(cli) == [f"  Needs you     {CAP_TOO_LOW}"]
    for _ in range(2):
        assert cli("classify", "--once", model=LabellingModel())[0] == 0
    assert host.notifications == [f"Classification needs you: {CAP_TOO_LOW}"]
    assert json.loads((db_path.parent / NEEDS_YOU_FILE_NAME).read_text()) == {
        "notified": ["cap_too_low"]
    }


def test_a_monthly_cap_hit_once_in_three_months_or_before_them_does_not_need_you(
    cli: Cli, conn: sqlite3.Connection
) -> None:
    capped_run(conn, datetime(2026, 9, 1, 6, 59, tzinfo=UTC))
    capped_run(conn, datetime(2026, 11, 10, 8, 0, tzinfo=UTC))

    assert status(cli) == []


def test_status_json_carries_each_needs_you_item_with_its_command(
    cli: Cli, old_days: History, db_path: Path
) -> None:
    code, out, err = cli(*STATUS, "--json")

    assert code == 0, err
    assert json.loads("\n".join(out))["classification"]["needs_you"] == [
        {
            "start": "2026-10-20T18:00:00+00:00",
            "end": "2026-11-04T12:00:00+00:00",
            "windows": 4248,
            "estimate_usd": pytest.approx(42.48),
            "command": backfill_command(db_path),
            "kind": "unlabelled",
        }
    ]
