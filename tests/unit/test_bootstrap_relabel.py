from __future__ import annotations

import sqlite3
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from classify_history import KEYED_HOST, NOW, ZONE, History
from cli_output import STATUS, PinNow, RunCli, section
from fake_host import FakeHost
from fake_model import LabellingModel, batch_windows, label

from computer_history.classify import ModelClient, ModelReply, ModelRequest, SpendCap
from computer_history.classify.bootstrap import days_at_cap
from computer_history.classify.spend import Reserve, Spend, fresh_reserve, relabel_cap
from computer_history.cli import app as cli_app
from computer_history.cli import classify as cli_classify
from computer_history.store.classification import (
    CLASSIFICATION_WINDOW,
    DecidedWindow,
    RunStatus,
    RunTotals,
    WindowLabel,
    WindowOutcome,
    blocks_between,
    bootstrap_relabel,
    finish_run,
    ledger_rows,
    record_correction,
    record_windows,
    start_run,
)
from computer_history.store.classification.blocks import BlockStatus

DAY = 24 * 60
EDGE = 6 * DAY
OLD_LABEL = WindowLabel(None, None, 0.9, "Worked on it", ())
CAP = SpendCap(daily_usd=2.0, monthly_usd=20.0)
QUEUED = "Queued: it starts at the next classification run."
NOT_QUEUED = "Not queued: the next work-types add offers it again (--yes queues it without asking)."
NO_RESERVE = Reserve(0.0, 0.0)
PER_WINDOW = 1 / 256
WORKDAY = 96
STARVED = "paused: the spend cap leaves nothing past the fresh-window reserve"
PAUSED = "  bootstrap re-label paused: the rest of the spend cap is kept for new windows"
ASKED = "Queue it? [y/N] "

Run = Callable[..., tuple[int, list[str], str]]


@pytest.fixture
def at_now(pin_now: PinNow, local_zone: Callable[[str], None]) -> PinNow:
    local_zone(ZONE)
    pin_now(NOW)
    return pin_now


@pytest.fixture
def add(run: RunCli, db_path: Path, at_now: PinNow) -> Run:
    def go(*argv: str) -> tuple[int, list[str], str]:
        return run(cli_app.CODE_LOCATION, "work-types", "add", *argv, "--db-path", str(db_path))

    return go


@pytest.fixture
def classify(run: RunCli, db_path: Path, monkeypatch: pytest.MonkeyPatch, at_now: PinNow) -> Run:
    def go(model: ModelClient) -> tuple[int, list[str], str]:
        monkeypatch.setattr(cli_classify, "OpenRouterClient", lambda key: model)
        return run(
            cli_app.CODE_LOCATION,
            "classify",
            "--once",
            "--db-path",
            str(db_path),
            host=FakeHost(keychain=dict(KEYED_HOST)),
        )

    return go


@pytest.fixture
def bootstrap_line(run: RunCli, db_path: Path, at_now: PinNow) -> Callable[[], list[str]]:
    def go() -> list[str]:
        code, out, err = run(
            cli_app.CODE_LOCATION, *STATUS, "--db-path", str(db_path), host=FakeHost()
        )
        assert code == 0, err
        return [
            line
            for line in section(out, "Classification:")
            if line.lstrip().startswith("bootstrap")
        ]

    return go


Answer = str | type[BaseException] | None


@pytest.fixture
def answers(monkeypatch: pytest.MonkeyPatch) -> Callable[[Answer], list[str]]:
    """Answer the y/N prompt at a terminal with the text, or by raising the exception, recording
    each prompt; None leaves no terminal to ask on."""

    def use(answer: Answer) -> list[str]:
        prompts: list[str] = []

        def fake_input(prompt: str) -> str:
            prompts.append(prompt)
            if isinstance(answer, type):
                raise answer
            assert answer is not None
            return answer

        monkeypatch.setattr("builtins.input", fake_input)
        monkeypatch.setattr(sys.stdin, "isatty", lambda: answer is not None)
        return prompts

    return use


def seed_labels(
    conn: sqlite3.Connection,
    starts: Sequence[datetime],
    *,
    sent: int,
    cost: float,
    started_at: datetime,
    input_tokens: int = 0,
    output_tokens: int = 0,
) -> int:
    """A finished run that labelled the windows, having sent that many at that cost."""
    run_id = start_run(
        conn,
        started_at=started_at,
        range_start=min(starts),
        range_end=max(starts) + CLASSIFICATION_WINDOW,
        model="test-model",
        digest_version=1,
    )
    record_windows(
        conn,
        run_id,
        [DecidedWindow(start, WindowOutcome.LABELLED, OLD_LABEL) for start in starts],
        now=started_at,
    )
    finish_run(
        conn,
        run_id,
        finished_at=started_at,
        status=RunStatus.COMPLETED,
        totals=RunTotals({WindowOutcome.LABELLED: sent}, input_tokens, output_tokens, cost),
    )
    return run_id


def history_windows(count: int) -> list[datetime]:
    first = NOW - timedelta(days=30)
    return [first + CLASSIFICATION_WINDOW * i for i in range(count)]


def coding(window: str) -> dict[str, object]:
    return {**label(window), "work_type": "coding"}


def outcomes_from(
    conn: sqlite3.Connection, history: History, start: float, end: float
) -> list[WindowOutcome]:
    return [row.outcome for row in ledger_rows(conn, history.at(start), history.at(end))]


class PricedPerWindow(LabellingModel):
    """Labels every window as coding at $1/256 a window, so the mean cost per window never
    moves."""

    def __init__(self) -> None:
        super().__init__(coding)

    def complete(self, request: ModelRequest) -> ModelReply:
        self.cost = PER_WINDOW * len(batch_windows(request))
        return super().complete(request)


def work_types_of(conn: sqlite3.Connection, history: History) -> dict[float, str | None]:
    """Each labelled window's work type by its minute after the history's start."""
    rows = conn.execute(
        "SELECT w.window_start, t.name FROM classification_windows AS w"
        " LEFT JOIN work_types AS t ON t.id = w.work_type_id WHERE w.outcome = ?",
        (WindowOutcome.LABELLED.value,),
    )
    return {
        (datetime.fromisoformat(start) - history.start).total_seconds() / 60: name
        for start, name in rows
    }


@pytest.fixture
def pricey_history(conn: sqlite3.Connection) -> None:
    """1,000 labelled windows, at $0.0025, 3,300 input and 300 output tokens a window sent."""
    seed_labels(
        conn,
        history_windows(1000),
        sent=10,
        cost=0.025,
        input_tokens=33_000,
        output_tokens=3_000,
        started_at=NOW - timedelta(days=2),
    )


PRICEY_ESTIMATE = (
    "Bootstrap re-label of all history: 1,000 windows, 3,300,000 input and 300,000 output"
    " tokens, about $2.50, 2 days at the spend cap."
)


def test_the_first_add_prints_the_estimate_and_queues_and_later_adds_queue_nothing(
    add: Run, conn: sqlite3.Connection, answers: Callable[[Answer], list[str]]
) -> None:
    seed_labels(conn, history_windows(10), sent=10, cost=0.1, started_at=NOW - timedelta(days=2))
    prompts = answers("n")

    code, out, err = add("--type", "coding", "--definition", "writing code")

    assert code == 0, err
    assert out[1:] == [
        "Added 1 work type: coding",
        "Bootstrap re-label of all history: 10 windows, 0 input and 0 output tokens, about"
        " $0.10, 1 day at the spend cap.",
        QUEUED,
    ]
    assert prompts == []
    queued = bootstrap_relabel(conn)
    assert queued is not None and queued.queued_at == NOW and queued.started_at is None

    code, out, err = add("--type", "writing", "--definition", "prose")

    assert code == 0, err
    assert out[1:] == ["Added 1 work type: writing"]
    assert bootstrap_relabel(conn) == queued


@pytest.mark.parametrize(
    ("answer", "queued"),
    [
        ("y", True),
        ("yes", True),
        ("n", False),
        ("", False),
        (EOFError, False),
        (KeyboardInterrupt, False),
    ],
    ids=["y", "yes", "n", "blank", "ctrl-d", "ctrl-c"],
)
@pytest.mark.usefixtures("pricey_history")
def test_above_two_dollars_add_asks_and_only_yes_queues(
    add: Run,
    conn: sqlite3.Connection,
    answers: Callable[[Answer], list[str]],
    answer: Answer,
    queued: bool,
) -> None:
    prompts = answers(answer)

    code, out, err = add("--type", "coding", "--definition", "writing code")

    assert code == 0, err
    assert prompts == [ASKED]
    assert out[1:3] == ["Added 1 work type: coding", PRICEY_ESTIMATE]
    ended = [""] if isinstance(answer, type) else []
    assert out[3:] == [*ended, QUEUED if queued else NOT_QUEUED]
    assert (bootstrap_relabel(conn) is not None) is queued
    assert [row[0] for row in conn.execute("SELECT name FROM work_types")] == ["coding"]


@pytest.mark.usefixtures("pricey_history")
def test_with_no_terminal_to_ask_on_add_does_not_queue_or_wait(
    add: Run, conn: sqlite3.Connection, answers: Callable[[Answer], list[str]]
) -> None:
    prompts = answers(None)

    code, out, err = add("--type", "coding", "--definition", "writing code")

    assert code == 0, err
    assert prompts == []
    assert out[1:] == ["Added 1 work type: coding", PRICEY_ESTIMATE, NOT_QUEUED]
    assert bootstrap_relabel(conn) is None


@pytest.mark.usefixtures("pricey_history")
def test_yes_queues_without_asking(
    add: Run, conn: sqlite3.Connection, answers: Callable[[Answer], list[str]]
) -> None:
    prompts = answers("n")

    code, out, err = add("--type", "coding", "--definition", "writing code", "--yes")

    assert code == 0, err
    assert prompts == []
    assert out[1:] == ["Added 1 work type: coding", PRICEY_ESTIMATE, QUEUED]
    assert bootstrap_relabel(conn) is not None


@pytest.mark.usefixtures("pricey_history")
def test_an_add_after_a_declined_bootstrap_offers_it_again(
    add: Run, conn: sqlite3.Connection, answers: Callable[[Answer], list[str]]
) -> None:
    answers("n")
    assert add("--type", "coding", "--definition", "writing code")[0] == 0
    answers("y")

    code, out, err = add("--type", "writing", "--definition", "prose")

    assert code == 0, err
    assert out[1:] == ["Added 1 work type: writing", PRICEY_ESTIMATE, QUEUED]
    assert bootstrap_relabel(conn) is not None


@pytest.mark.parametrize(
    ("cost", "cap", "reserve", "spent", "days"),
    [
        (0.0, CAP, NO_RESERVE, Spend(0.0, 0.0), 0),
        (1.5, CAP, NO_RESERVE, Spend(1.0, 1.0), 2),
        (2.0, CAP, NO_RESERVE, Spend(0.0, 0.0), 1),
        (6.0, CAP, NO_RESERVE, Spend(0.0, 0.0), 3),
        (6.0, CAP, NO_RESERVE, Spend(0.0, 17.0), 15),
        (2.0, CAP, Reserve(0.5, 0.75), Spend(0.0, 0.0), 3),
        (1.0, SpendCap(0.0, 0.0), NO_RESERVE, Spend(0.0, 0.0), None),
    ],
    ids=[
        "nothing",
        "today-half-spent",
        "one-full-day",
        "three-days",
        "month-nearly-spent",
        "fresh-reserve",
        "zero-cap",
    ],
)
def test_days_at_the_cap_count_each_day_the_relabel_limits_leave_room_for(
    local_zone: Callable[[str], None],
    cost: float,
    cap: SpendCap,
    reserve: Reserve,
    spent: Spend,
    days: int | None,
) -> None:
    local_zone(ZONE)

    assert days_at_cap(cost, cap, reserve, spent, NOW) == days


def test_at_a_zero_cap_the_estimate_says_the_bootstrap_never_finishes(
    add: Run, conn: sqlite3.Connection, db_path: Path
) -> None:
    seed_labels(conn, history_windows(10), sent=10, cost=0.5, started_at=NOW - timedelta(days=2))
    (db_path.parent / "agent-config.json").write_text('{"classifier": {"daily_cap_usd": 0}}')

    code, out, err = add("--type", "coding", "--definition", "writing code")

    assert code == 0, err
    assert out[2] == (
        "Bootstrap re-label of all history: 10 windows, 0 input and 0 output tokens, about"
        " $0.50, never at the current spend cap."
    )


def test_add_logs_a_problem_in_the_classifier_config(
    add: Run, conn: sqlite3.Connection, db_path: Path
) -> None:
    (db_path.parent / "agent-config.json").write_text('{"classifier": {"daily_cap_usd": "x"}}')

    code, _, err = add("--type", "coding", "--definition", "writing code")

    assert code == 0, err
    assert "classifier config problem" in err
    assert "classifier.daily_cap_usd must be a number from 0 to 100, using 2" in err


@pytest.mark.parametrize(
    ("windows", "since", "per_day"),
    [
        (0, timedelta(days=7), WORKDAY),
        (28, timedelta(days=7), WORKDAY),
        (200, timedelta(days=1), 200),
    ],
    ids=["none-last-week", "under-a-workday", "over-a-workday"],
)
def test_the_reserve_keeps_a_day_of_fresh_windows_at_least_a_workday_and_a_full_call(
    local_zone: Callable[[str], None],
    conn: sqlite3.Connection,
    windows: int,
    since: timedelta,
    per_day: int,
) -> None:
    local_zone(ZONE)
    first = NOW - since if windows else NOW - timedelta(days=30)
    seed_labels(
        conn,
        [first + CLASSIFICATION_WINDOW * i for i in range(max(windows, 1))],
        sent=8,
        cost=8 * PER_WINDOW,
        started_at=NOW - timedelta(days=1),
    )

    reserve = fresh_reserve(conn, NOW)

    fresh = per_day * PER_WINDOW
    assert reserve == Reserve(fresh, 6 * PER_WINDOW)
    assert relabel_cap(CAP, reserve, NOW) == SpendCap(
        2.0 - fresh - 6 * PER_WINDOW, 20.0 - fresh * 13 - 6 * PER_WINDOW
    )


def test_the_next_run_labels_fresh_windows_first_then_all_history_newest_day_first(
    add: Run,
    classify: Run,
    bootstrap_line: Callable[[], list[str]],
    conn: sqlite3.Connection,
) -> None:
    history = History(conn, NOW - timedelta(days=20))
    history.active(0, 10)
    seed_labels(
        conn,
        [history.at(0), history.at(5)],
        sent=2,
        cost=0.0008,
        started_at=NOW - timedelta(days=20),
    )
    corrected_id = record_correction(
        conn, history.at(0), history.at(5), project_id=None, work_type_id=None, tags=(), now=NOW
    )
    history.active(EDGE, EDGE + 10)
    history.settle(EDGE + 10)
    assert classify(LabellingModel())[0] == 0
    assert add("--type", "coding", "--definition", "writing code")[0] == 0
    assert bootstrap_line() == ["  bootstrap     re-label queued, starts at the next run"]
    history.active(EDGE + 10, EDGE + 20)
    history.settle(EDGE + 20)
    model = LabellingModel(coding)

    code, out, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [history.key(EDGE + 10), history.key(EDGE + 15)],
        [history.key(EDGE), history.key(EDGE + 5)],
        [history.key(5)],
    ]
    assert "  3 windows labelled again for the bootstrap re-label" in out
    assert work_types_of(conn, history) == {
        0: None,
        5: "coding",
        EDGE: "coding",
        EDGE + 5: "coding",
        EDGE + 10: "coding",
        EDGE + 15: "coding",
    }
    [corrected] = [
        b for b in blocks_between(conn, history.at(0), history.at(10)) if b.id == corrected_id
    ]
    assert corrected.status is BlockStatus.CORRECTED
    assert (corrected.started_at, corrected.ended_at) == (history.at(0), history.at(5))
    done = bootstrap_relabel(conn)
    assert done is not None and done.finished_at == NOW
    assert bootstrap_line() == []

    model = LabellingModel(coding)
    assert classify(model)[0] == 0
    assert model.requests == []


def test_with_no_windows_last_week_the_reserve_still_keeps_a_workday_for_a_full_next_hour(
    add: Run,
    classify: Run,
    bootstrap_line: Callable[[], list[str]],
    at_now: PinNow,
    conn: sqlite3.Connection,
    db_path: Path,
) -> None:
    (db_path.parent / "agent-config.json").write_text('{"classifier": {"daily_cap_usd": 0.5}}')
    history = History(conn, NOW - timedelta(days=20))
    history.active(0, 130 * 5)
    old = [history.at(5 * i) for i in range(130)]
    seed_labels(conn, old, sent=6, cost=6 * PER_WINDOW, started_at=NOW - timedelta(days=2))
    history.settle(EDGE + 5)
    assert add("--type", "coding", "--definition", "writing code", "--yes")[0] == 0
    model = PricedPerWindow()

    code, out, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [history.key(5 * i) for i in range(batch * 6, batch * 6 + 6)] for batch in range(4)
    ]
    assert PAUSED in out
    assert not any("capped" in line for line in out)
    assert bootstrap_line() == ["  bootstrap     20 of 21 days done"]

    at_now(NOW + timedelta(hours=1))
    history.active(EDGE + 60, EDGE + 120)
    history.settle(EDGE + 120)
    model = PricedPerWindow()

    code, out, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [history.key(EDGE + m) for m in range(60, 90, 5)],
        [history.key(EDGE + m) for m in range(90, 120, 5)],
    ]
    assert outcomes_from(conn, history, EDGE + 60, EDGE + 120) == [WindowOutcome.LABELLED] * 12
    assert PAUSED in out
    assert not any("capped" in line for line in out)


def test_status_says_the_bootstrap_is_paused_when_the_cap_leaves_nothing_past_the_reserve(
    add: Run,
    classify: Run,
    bootstrap_line: Callable[[], list[str]],
    conn: sqlite3.Connection,
    db_path: Path,
) -> None:
    (db_path.parent / "agent-config.json").write_text('{"classifier": {"daily_cap_usd": 0.3}}')
    history = History(conn, NOW - timedelta(days=20))
    history.active(0, 10)
    seed_labels(
        conn,
        [history.at(0), history.at(5)],
        sent=6,
        cost=6 * PER_WINDOW,
        started_at=NOW - timedelta(days=2),
    )
    history.settle(EDGE + 5)
    assert add("--type", "coding", "--definition", "writing code")[0] == 0
    assert bootstrap_line() == [
        f"  bootstrap     re-label queued, starts at the next run; {STARVED}"
    ]
    model = PricedPerWindow()

    code, _, err = classify(model)

    assert code == 0, err
    assert model.requests == []
    assert bootstrap_line() == [f"  bootstrap     20 of 21 days done; {STARVED}"]


def test_a_relabelled_windows_hint_ignores_windows_still_waiting_for_their_relabel(
    add: Run, classify: Run, conn: sqlite3.Connection
) -> None:
    history = History(conn, datetime(2026, 10, 30, 6, 50, tzinfo=UTC))
    history.active(0, 5)
    history.active(15, 20)
    seed_labels(
        conn,
        [history.at(0), history.at(15)],
        sent=2,
        cost=2 * PER_WINDOW,
        started_at=NOW - timedelta(days=2),
    )
    History(conn, NOW - timedelta(days=14)).settle(5)
    assert add("--type", "coding", "--definition", "writing code")[0] == 0
    model = PricedPerWindow()

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [history.key(15)],
        [history.key(0)],
    ]
    assert not any("Hint, not a rule" in m.content for m in model.requests[0].messages)
