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
from fake_model import LabellingModel, batch_windows

from computer_history.classify import (
    API_KEY_ACCOUNT,
    API_KEY_SERVICES,
    NEEDS_YOU_FILE_NAME,
    ModelClient,
)
from computer_history.cli import app as cli_app
from computer_history.cli import classify as cli_classify
from computer_history.cli import classify_backfill as cli_classify_backfill
from computer_history.sources.capture_spool import agent_config_path
from computer_history.store import (
    Profile,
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
BACKFILL_COMMAND = (
    "computer-history classify-backfill --from 2026-10-20T11:00 --to 2026-11-04T04:00"
)
UNLABELLED_NOTICE = (
    "Classification needs you: 4,248 windows before 2026-11-04 04:00 are unlabelled, past the"
    " horizon. Run `computer-history status`."
)
CAP_NOTICE = (
    "Classification needs you: the monthly spend cap was hit in 2 of the last 3 months."
    " Run `computer-history status`."
)

Cli = Callable[..., tuple[int, list[str], str]]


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
    and any question by the answer given."""
    local_zone(ZONE)
    pin_now(NOW)

    def go(
        *argv: str, model: ModelClient | None = None, answer: str = ""
    ) -> tuple[int, list[str], str]:
        if model is not None:
            monkeypatch.setattr(cli_classify, "OpenRouterClient", lambda key: model)
            monkeypatch.setattr(cli_classify_backfill, "OpenRouterClient", lambda key: model)
        monkeypatch.setattr("sys.stdin", io.StringIO(answer))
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
    assert out[1:] == [
        "Backfill 2026-10-20 11:00 to 2026-10-22 00:00: 444 windows (1d 13h) still to do",
        "  estimated cost: at most $4.44, since AFK and empty windows need no model call",
        "  counts against the spend cap: $0.00 spent today, $0.00 this month; the newest"
        " windows go first and the run stops where the cap would be crossed",
        "Label them? [y/N] Nothing labelled.",
    ]
    assert model.requests == []
    assert outcomes(conn, old_days) == {}
    assert runs(conn) == []


def test_backfill_with_no_answer_at_all_does_nothing(
    cli: Cli, conn: sqlite3.Connection, old_days: History
) -> None:
    code, out, _ = cli("classify-backfill", *RANGE, model=LabellingModel())

    assert code == 0
    assert out[-1] == "Nothing labelled."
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


def test_backfill_under_the_cap_labels_the_whole_range(
    cli: Cli, conn: sqlite3.Connection, old_days: History
) -> None:
    code, out, err = cli("classify-backfill", *RANGE, model=LabellingModel(), answer="yes\n")

    assert code == 0, err
    assert set(outcomes(conn, old_days).values()) == {WindowOutcome.LABELLED}
    assert out[4].startswith("Label them? [y/N] Classified 444 windows from 2026-10-20 11:00 to")
    assert cli("classify-backfill", *RANGE)[1][1:] == [
        "Nothing to backfill: every window from 2026-10-20 11:00 to 2026-10-22 00:00 is decided."
    ]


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


def test_retry_failed_clears_failed_windows_and_the_next_run_retries_them(
    cli: Cli, conn: sqlite3.Connection
) -> None:
    morning = History(conn, NOW - timedelta(hours=18))
    morning.active(0, 10)
    morning.settle(10)
    run_id = start_run(
        conn,
        started_at=NOW - timedelta(hours=1),
        range_start=morning.at(0),
        range_end=morning.at(10),
        model="m",
        digest_version=1,
    )
    for minute, attempts in ((0, 3), (5, 1)):
        conn.execute(
            "INSERT INTO classification_windows (window_start, run_id, outcome, attempts)"
            " VALUES (?, ?, 'failed', ?)",
            (morning.at(minute).strftime("%Y-%m-%dT%H:%M:%S.000000Z"), run_id, attempts),
        )

    code, out, err = cli("classify-backfill", "--retry-failed")

    assert code == 0, err
    assert out[1:] == [
        "Cleared 2 failed windows: the next `classify --once` tries those inside the horizon"
        " again, `classify-backfill` those before it."
    ]
    assert cli("classify-backfill", "--retry-failed")[1][1:] == ["No failed windows to retry."]
    model = LabellingModel()
    assert cli("classify", "--once", model=model)[0] == 0
    assert [batch_windows(request) for request in model.requests] == [
        [morning.key(0), morning.key(5)]
    ]
    assert set(outcomes(conn, morning).values()) == {WindowOutcome.LABELLED}


def status(cli: Cli) -> list[str]:
    code, out, err = cli(*STATUS)
    assert code == 0, err
    return [line for line in section(out, "Classification:") if "Needs you" in line]


def test_unlabelled_time_past_the_horizon_needs_you_until_backfilled_and_notifies_once(
    cli: Cli, conn: sqlite3.Connection, old_days: History, host: FakeHost, db_path: Path
) -> None:
    assert status(cli) == [
        "  Needs you     4,248 windows (14d 18h) before 2026-11-04 04:00 are unlabelled, past"
        f" the horizon; at most $42.48 to label with `{BACKFILL_COMMAND}`"
    ]

    for _ in range(2):
        assert cli("classify", "--once", model=LabellingModel())[0] == 0

    assert host.notifications == [UNLABELLED_NOTICE]
    backfill = BACKFILL_COMMAND.removeprefix("computer-history ").split()
    code, _, err = cli(*backfill, model=LabellingModel(), answer="y\n")
    assert code == 0, err
    assert status(cli) == []
    assert cli("classify", "--once", model=LabellingModel())[0] == 0
    assert json.loads((db_path.parent / NEEDS_YOU_FILE_NAME).read_text()) == {"notified": []}


def test_a_needs_you_notification_not_shown_is_tried_again_next_run(
    cli: Cli, old_days: History, host: FakeHost
) -> None:
    host.notify_error = "notifications are off"
    assert cli("classify", "--once", model=LabellingModel())[0] == 0
    host.notify_error = None

    assert cli("classify", "--once", model=LabellingModel())[0] == 0

    assert host.notifications == [UNLABELLED_NOTICE]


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
    cli: Cli, conn: sqlite3.Connection, host: FakeHost
) -> None:
    morning = History(conn, NOW - timedelta(hours=18))
    morning.active(0, 10)
    morning.settle(10)
    capped_run(conn, datetime(2026, 9, 1, 8, 0, tzinfo=UTC))
    capped_run(conn, datetime(2026, 11, 10, 8, 0, tzinfo=UTC))

    assert status(cli) == [
        "  Needs you     the monthly spend cap was hit in 2 of the last 3 months (2026-09,"
        " 2026-11); raise classifier.monthly_cap_usd (now $20.00) in the config file"
    ]
    for _ in range(2):
        assert cli("classify", "--once", model=LabellingModel())[0] == 0
    assert host.notifications == [CAP_NOTICE]


def test_a_monthly_cap_hit_once_in_three_months_or_before_them_does_not_need_you(
    cli: Cli, conn: sqlite3.Connection
) -> None:
    capped_run(conn, datetime(2026, 9, 1, 6, 59, tzinfo=UTC))
    capped_run(conn, datetime(2026, 11, 10, 8, 0, tzinfo=UTC))

    assert status(cli) == []


def test_status_json_carries_each_needs_you_item_with_its_command(
    cli: Cli, old_days: History
) -> None:
    code, out, err = cli(*STATUS, "--json")

    assert code == 0, err
    assert json.loads("\n".join(out))["classification"]["needs_you"] == [
        {
            "start": "2026-10-20T18:00:00+00:00",
            "end": "2026-11-04T12:00:00+00:00",
            "windows": 4248,
            "estimate_usd": pytest.approx(42.48),
            "command": BACKFILL_COMMAND,
            "kind": "unlabelled",
        }
    ]
