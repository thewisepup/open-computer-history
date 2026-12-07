from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from classify_history import History
from cli_output import PinNow, RunCli
from fake_host import FakeHost
from fake_model import (
    FakeModel,
    LabellingModel,
    label,
    labels_reply,
    rate_limited,
    timed_out,
)

from computer_history.classify import (
    API_KEY_ACCOUNT,
    API_KEY_SERVICES,
    CALL_RETENTION,
    MODEL,
    ModelCallFailed,
    ModelClient,
    ModelReply,
    ModelRequest,
    prompt_messages,
)
from computer_history.classify.client import wire_messages
from computer_history.classify.digest import DIGEST_VERSION
from computer_history.cli import app as cli_app
from computer_history.cli import classify as cli_classify
from computer_history.store import Profile
from computer_history.store.classification import (
    ClassificationCall,
    ProjectStatus,
    RunStatus,
    RunTotals,
    WindowOutcome,
    finish_run,
    insert_call,
    start_run,
)

ZONE = "America/Los_Angeles"
MORNING = datetime(2026, 11, 17, 18, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
KEY = "sk-or-v1-" + "0123456789abcdef" * 4
PROJECT = "Computer History"
SECRET_TITLE = "Q3 salaries for Jordan.xlsx"
SECRET_URL = "https://bank.example.com/accounts/4417"
REPLY_SUMMARY = "Reviewed Jordan's salary sheet"

Cli = Callable[..., tuple[int, list[str], str]]


@pytest.fixture
def cli(
    run: RunCli,
    db_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pin_now: PinNow,
    local_zone: Callable[[str], None],
) -> Cli:
    """The CLI on the test database at NOW in ZONE, any model call answered by the model given."""
    local_zone(ZONE)
    pin_now(NOW)

    def go(
        *argv: str, model: ModelClient | None = None, keyed: bool = True
    ) -> tuple[int, list[str], str]:
        if model is not None:
            monkeypatch.setattr(cli_classify, "OpenRouterClient", lambda key: model)
        flags = [arg for arg in argv if arg.startswith("--log-level")]
        rest = [arg for arg in argv if arg not in flags]
        keychain = {(API_KEY_SERVICES[Profile.DEV], API_KEY_ACCOUNT): KEY} if keyed else {}
        host = FakeHost(keychain=keychain)
        return run(cli_app.CODE_LOCATION, *flags, *rest, "--db-path", str(db_path), host=host)

    return go


@pytest.fixture
def morning(conn: sqlite3.Connection) -> History:
    return History(conn, MORNING)


def add_project(conn: sqlite3.Connection, name: str) -> None:
    conn.execute(
        "INSERT INTO projects (name, match_key, status, created_at)"
        " VALUES (?, ?, ?, '2026-11-01T00:00:00.000000Z')",
        (name, name.lower(), ProjectStatus.CONFIRMED.value),
    )


def call_rows(conn: sqlite3.Connection) -> list[dict[str, object]]:
    conn.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in conn.execute("SELECT * FROM classification_calls ORDER BY id")]
    finally:
        conn.row_factory = None


def test_each_call_writes_one_row_with_its_exact_prompt_reply_and_cost(
    cli: Cli, conn: sqlite3.Connection, morning: History
) -> None:
    add_project(conn, PROJECT)
    morning.active(0, 10)
    morning.settle(10)
    model = LabellingModel(lambda window: label(window, PROJECT))

    code, _, err = cli("classify", "--once", model=model)

    assert code == 0, err
    [row] = call_rows(conn)
    [request] = model.requests
    assert json.loads(str(row["prompt"])) == wire_messages(request.messages)
    assert prompt_messages(str(row["prompt"])) == list(request.messages)
    assert json.loads(str(row["window_starts"])) == [
        "2026-11-17T18:00:00.000000Z",
        "2026-11-17T18:05:00.000000Z",
    ]
    assert json.loads(str(row["reply"]))["labels"][0]["project"] == PROJECT
    assert {key: row[key] for key in row if key not in ("prompt", "window_starts", "reply")} == {
        "id": 1,
        "run_id": 1,
        "validation_errors": None,
        "input_tokens": 20_000,
        "output_tokens": 300,
        "cost": 0.0004,
        "latency_ms": row["latency_ms"],
        "model": MODEL,
        "digest_version": DIGEST_VERSION,
        "created_at": "2026-11-18T12:00:00.000000Z",
    }


def test_every_attempt_keeps_its_row_with_its_errors(
    cli: Cli, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 5)
    morning.settle(5)
    morning.active(120, 125)
    morning.settle(125)
    model = FakeModel(labels_reply(label(morning.key(0), summary="")), timed_out(), rate_limited())

    code, _, _ = cli("classify", "--once", model=model)

    assert code == 1
    rejected, timed, failed = call_rows(conn)
    assert (rejected["reply"], rejected["validation_errors"]) == (
        json.dumps({"labels": [label(morning.key(0), summary="")]}),
        '["empty-summary: 2026-11-17T18:00:00Z"]',
    )
    assert (timed["reply"], timed["input_tokens"], timed["cost"]) == (None, None, None)
    assert json.loads(str(timed["validation_errors"])) == [
        "ModelTimeout: OpenRouter did not answer within 120s"
    ]
    assert (failed["reply"], failed["input_tokens"], failed["cost"]) == (None, None, None)
    assert json.loads(str(failed["validation_errors"])) == [
        "ModelRateLimited: OpenRouter is rate-limiting calls: Rate limit exceeded"
    ]


def old_run(conn: sqlite3.Connection, *, labelled: int = 0, afk: int = 0) -> int:
    """A run 40 days before NOW, finished with the windows given."""
    run_id = start_run(
        conn,
        started_at=NOW - timedelta(days=40),
        range_start=MORNING,
        range_end=MORNING,
        model=MODEL,
        digest_version=DIGEST_VERSION,
    )
    windows = {WindowOutcome.LABELLED: labelled, WindowOutcome.AFK: afk}
    finish_run(
        conn,
        run_id,
        finished_at=NOW - timedelta(days=40),
        status=RunStatus.COMPLETED,
        totals=RunTotals(windows, 0, 0, 0.0),
    )
    return run_id


def add_calls_aged(conn: sqlite3.Connection, run_id: int, *ages: timedelta) -> None:
    for age in ages:
        insert_call(
            conn,
            ClassificationCall(
                run_id, (MORNING,), "[]", None, (), None, None, None, 0, MODEL, 1, NOW - age
            ),
        )


KEPT_AND_EXPIRED = (CALL_RETENTION + timedelta(minutes=1), CALL_RETENTION - timedelta(minutes=1))


def test_a_run_prunes_calls_older_than_thirty_days(
    cli: Cli, conn: sqlite3.Connection, morning: History
) -> None:
    add_calls_aged(conn, old_run(conn, labelled=1), *KEPT_AND_EXPIRED)
    morning.active(0, 5)
    morning.settle(5)

    code, _, err = cli("classify", "--once", model=LabellingModel())

    assert code == 0, err
    assert [row["created_at"] for row in call_rows(conn)] == [
        "2026-10-19T12:01:00.000000Z",
        "2026-11-18T12:00:00.000000Z",
    ]


@pytest.mark.parametrize(
    ("keyed", "settled", "exit_code"),
    [(False, True, 1), (True, False, 0)],
    ids=["no-api-key", "nothing-settled"],
)
def test_classify_prunes_expired_calls_even_when_it_classifies_nothing(
    cli: Cli,
    conn: sqlite3.Connection,
    morning: History,
    keyed: bool,
    settled: bool,
    exit_code: int,
) -> None:
    add_calls_aged(conn, old_run(conn, labelled=1), *KEPT_AND_EXPIRED)
    if settled:
        morning.active(0, 5)
        morning.settle(5)

    code, _, err = cli("classify", "--once", model=FakeModel(), keyed=keyed)

    assert code == exit_code, err
    assert [row["created_at"] for row in call_rows(conn)] == ["2026-10-19T12:01:00.000000Z"]


class BrokenModel(ModelClient):
    def complete(self, request: ModelRequest) -> ModelReply:
        raise RuntimeError(f"stalled reading {SECRET_TITLE}")


def test_a_call_ended_by_any_other_error_keeps_its_row_with_only_the_error_type(
    cli: Cli, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 5)
    morning.settle(5)

    code, _, _ = cli("classify", "--once", model=BrokenModel())

    assert code == 1
    [row] = call_rows(conn)
    assert (row["reply"], row["validation_errors"]) == (None, '["RuntimeError"]')


def test_inspect_shows_the_ledger_row_run_call_reply_and_errors_without_the_prompt(
    cli: Cli, conn: sqlite3.Connection, morning: History
) -> None:
    add_project(conn, PROJECT)
    morning.active(0, 10, title=SECRET_TITLE)
    morning.settle(10)
    model = LabellingModel(lambda w: label(w, PROJECT, summary=REPLY_SUMMARY, tags=["sqlite"]))
    assert cli("classify", "--once", model=model)[0] == 0

    code, out, err = cli("classify", "inspect", "--window", "2026-11-17T10:07")

    assert code == 0, err
    reply = json.loads(str(call_rows(conn)[0]["reply"]))
    prompt_size = sum(len(message.content) for message in model.requests[0].messages)
    assert out[1:] == [
        "Window 2026-11-17 10:05-10:10 (local time), 2026-11-17T18:05:00Z",
        "Ledger: labelled by run 1, attempt 1",
        f"  {PROJECT}, confidence 0.90",
        f"  summary: {REPLY_SUMMARY}",
        "  tags: sqlite",
        f"Run 1: completed, started 2026-11-18 04:00, {MODEL}, digest v{DIGEST_VERSION}",
        "  2 windows (2 labelled) from 2026-11-17 10:00 to 2026-11-17 10:10",
        "  20000 input and 300 output tokens, $0.0004",
        "Call 1 (run 1) at 2026-11-18 04:00: 2 windows, 0.0s,"
        " 20000 input and 300 output tokens, $0.0004",
        f"  prompt: 2 messages, {prompt_size} characters (--show-prompt prints it)",
        "  reply:",
        f"    {json.dumps(reply)}",
        "  errors: none",
    ]
    assert SECRET_TITLE not in "\n".join(out)


def test_inspect_with_show_prompt_prints_each_message_of_the_prompt(
    cli: Cli, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 5, title=SECRET_TITLE)
    morning.settle(5)
    model = LabellingModel()
    assert cli("classify", "--once", model=model)[0] == 0

    code, out, err = cli("classify", "inspect", "--window", "2026-11-17T18:00:00Z", "--show-prompt")

    assert code == 0, err
    [request] = model.requests
    system, user = request.messages
    start = out.index("  prompt:")
    shown = out[start + 1 : out.index("  reply:")]
    assert shown == [
        "    [system]",
        *(f"    {line}" for line in system.content.splitlines()),
        "    [user]",
        *(f"    {line}" for line in user.content.splitlines()),
    ]
    assert any(SECRET_TITLE in line for line in shown)


def test_inspect_of_an_undecided_window_says_it_is_still_to_do(
    cli: Cli, conn: sqlite3.Connection
) -> None:
    code, out, err = cli("classify", "inspect", "--window", "2026-11-17T10:00")

    assert code == 0, err
    assert out[1:] == [
        "Window 2026-11-17 10:00-10:05 (local time), 2026-11-17T18:00:00Z",
        "Ledger: no row, so the window is still to do",
        "Calls: none kept for this window",
    ]


def test_runs_lists_recent_runs_with_outcome_cost_and_error_counts(
    cli: Cli, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 5)
    morning.afk(5, 10, afk=True)
    morning.settle(10)
    empty_summary = labels_reply(label(morning.key(0), summary=""))
    assert cli("classify", "--once", model=FakeModel(empty_summary))[0] == 0
    morning.active(120, 125)
    morning.settle(125)
    assert cli("classify", "--once", model=FakeModel(rate_limited()))[0] == 1

    code, out, err = cli("classify", "runs")

    assert code == 0, err
    assert out[1:] == [
        "Recent classification runs, newest first:",
        "  run 2  2026-11-18 04:00  failed (ModelRateLimited)  22 windows (22 unobserved)  1 call,"
        " 1 failed  $0.0004",
        "  run 1  2026-11-18 04:00  completed  2 windows (1 afk, 1 failed)  1 call, 1 failed"
        "  $0.0004",
    ]
    assert cli("classify", "runs", "--limit", "1")[1][1:] == out[1:3]


def test_runs_says_calls_pruned_only_for_an_old_run_that_made_calls(
    cli: Cli, conn: sqlite3.Connection
) -> None:
    old_run(conn, afk=3)
    old_run(conn, labelled=2)

    code, out, err = cli("classify", "runs")

    assert code == 0, err
    assert out[2:] == [
        "  run 2  2026-10-09 05:00  completed  2 windows (2 labelled)  calls pruned  $0.0000",
        "  run 1  2026-10-09 05:00  completed  3 windows (3 afk)  0 calls, 0 failed  $0.0000",
    ]


def test_runs_with_no_runs_says_so(cli: Cli, conn: sqlite3.Connection) -> None:
    assert cli("classify", "runs")[1][1:] == ["No classification runs yet."]


def test_classify_needs_once_or_a_subcommand(
    cli: Cli, conn: sqlite3.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_:
        cli("classify")

    assert exit_.value.code == 2
    assert "give either --once or one of inspect and runs" in capsys.readouterr().err


def test_classification_log_lines_carry_ids_and_never_captured_or_reply_text(
    cli: Cli, conn: sqlite3.Connection, morning: History, log_dir: Path
) -> None:
    add_project(conn, PROJECT)
    morning.active(0, 10, "Microsoft Excel", SECRET_TITLE)
    morning.tab(0, 10, SECRET_URL, SECRET_TITLE)
    morning.settle(10)
    morning.active(120, 125, "Microsoft Excel", SECRET_TITLE)
    morning.active(240, 245, "Microsoft Excel", SECRET_TITLE)
    morning.settle(245)
    good = labels_reply(
        label(morning.key(0), PROJECT, summary=REPLY_SUMMARY, tags=["jordan-salary"]),
        label(morning.key(5), PROJECT, summary=REPLY_SUMMARY),
    )
    rejected = labels_reply(
        label(morning.key(120), "Jordan's secret project", summary=REPLY_SUMMARY)
    )
    failed = ModelCallFailed(f"OpenRouter answered 400: cannot read {SECRET_TITLE} at {SECRET_URL}")
    model = FakeModel(good, rejected, failed)

    code, _, err = cli("--log-level=DEBUG", "classify", "--once", model=model)

    assert code == 1, err
    lines = [line for path in log_dir.iterdir() for line in path.read_text().splitlines()]
    forbidden = (SECRET_TITLE, "bank.example.com", "4417", REPLY_SUMMARY, "jordan", "Jordan")
    leaked = [line for line in lines for text in forbidden if text in line]
    assert not leaked
    records = [json.loads(line) for line in lines]
    classify_records = [r for r in records if r["logger"].startswith("computer_history.classify")]
    assert {r["msg"] for r in classify_records} == {
        "model call answered",
        "window labelled",
        "window rejected",
        "classification run finished",
    }
    assert all(r["classification_run"] == 1 for r in classify_records)
    [summary] = [r for r in classify_records if r["msg"] == "classification run finished"]
    assert (summary["outcome"], summary["error"], summary["calls"]) == (
        "failed",
        "ModelCallFailed",
        3,
    )
    per_call = [r for r in classify_records if r["msg"] != "classification run finished"]
    assert {(r["msg"], r["call"]) for r in per_call} == {
        ("model call answered", 1),
        ("window labelled", 1),
        ("model call answered", 2),
        ("window rejected", 2),
    }
