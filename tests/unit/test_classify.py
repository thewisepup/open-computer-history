from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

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
from cli_output import PinNow, RunCli
from fake_host import FakeHost
from fake_model import (
    FakeModel,
    Label,
    LabellingModel,
    Scripted,
    batch_windows,
    cut_off,
    label,
    labels_reply,
    malformed,
    rate_limited,
    timed_out,
)

from computer_history.classify import (
    ModelClient,
    ModelReply,
    ModelRequest,
    add_new_work_types,
)
from computer_history.classify.labels import MIN_CONFIDENCE
from computer_history.classify.run import BATCH_ATTEMPTS
from computer_history.classify.windows import observe_windows
from computer_history.cli import app as cli_app
from computer_history.cli import classify as cli_classify
from computer_history.store.classification import (
    DecidedWindow,
    NewWorkType,
    WindowLabel,
    WindowOutcome,
    blocks_between,
    ledger_rows,
    record_windows,
    start_run,
)
from computer_history.store.classification.ledger import MAX_WINDOW_ATTEMPTS

MORNING = datetime(2026, 11, 17, 18, 0, tzinfo=UTC)
LATE_EVENING = datetime(2026, 11, 18, 7, 30, tzinfo=UTC)


class Classify(Protocol):
    def __call__(
        self, model: ModelClient, host: FakeHost | None = None
    ) -> tuple[int, list[str], str]: ...


RunTimeline = Callable[..., tuple[int, list[str], str]]


@pytest.fixture
def at_now(pin_now: PinNow, local_zone: Callable[[str], None]) -> None:
    local_zone(ZONE)
    pin_now(NOW)


@pytest.fixture
def classify(run: RunCli, db_path: Path, monkeypatch: pytest.MonkeyPatch, at_now: None) -> Classify:
    def go(model: ModelClient, host: FakeHost | None = None) -> tuple[int, list[str], str]:
        monkeypatch.setattr(cli_classify, "OpenRouterClient", lambda key: model)
        return run(
            cli_app.CODE_LOCATION,
            "classify",
            "--once",
            "--db-path",
            str(db_path),
            host=FakeHost(keychain=dict(KEYED_HOST)) if host is None else host,
        )

    return go


@pytest.fixture
def timeline(run: RunCli, db_path: Path, at_now: None) -> RunTimeline:
    def go(*argv: str) -> tuple[int, list[str], str]:
        return run(cli_app.CODE_LOCATION, "timeline", "--db-path", str(db_path), *argv)

    return go


@pytest.fixture
def morning(conn: sqlite3.Connection) -> History:
    return History(conn, MORNING)


def attempts(conn: sqlite3.Connection, history: History) -> dict[float, tuple[str, int]]:
    rows = conn.execute("SELECT window_start, outcome, attempts FROM classification_windows")
    return {
        (datetime.fromisoformat(start) - history.start).total_seconds() / 60: (outcome, tries)
        for start, outcome, tries in rows
    }


def labels(conn: sqlite3.Connection, history: History) -> list[WindowLabel | None]:
    return [row.label for row in ledger_rows(conn, history.at(-60), history.at(24 * 60))]


def stored_blocks(
    conn: sqlite3.Connection, history: History
) -> list[tuple[float, float, str | None]]:
    return [
        (
            (block.started_at - history.start).total_seconds() / 60,
            (block.ended_at - history.start).total_seconds() / 60,
            block.project,
        )
        for block in blocks_between(conn, history.at(-60), history.at(24 * 60))
    ]


def test_classify_once_labels_settled_windows_and_decides_afk_ones_without_a_call(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    project_id = add_project(conn, PROJECT)
    morning.active(0, 15)
    morning.afk(15, 25, afk=True)
    morning.settle(25)
    model = LabellingModel(lambda window: label(window, PROJECT, tags=["sqlite"]))

    code, out, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [morning.key(0), morning.key(5), morning.key(10)]
    ]
    assert outcomes(conn, morning) == {
        0: WindowOutcome.LABELLED,
        5: WindowOutcome.LABELLED,
        10: WindowOutcome.LABELLED,
        15: WindowOutcome.AFK,
        20: WindowOutcome.AFK,
    }
    assert labels(conn, morning)[0] == WindowLabel(
        project_id, None, 0.9, "Worked on it", ("sqlite",)
    )
    assert stored_blocks(conn, morning) == [(0, 15, PROJECT)]
    assert out[1:] == [
        "Classified 5 windows from 2026-11-17 10:00 to 2026-11-17 10:25 (run 1): 3 labelled, 2 afk",
        "  1 model call, 20000 input and 300 output tokens, $0.0004",
        "  1 block rebuilt",
    ]


def label_properties(request: ModelRequest) -> dict[str, Any]:
    found: Any = request.schema
    return found["properties"]["labels"]["items"]["properties"]


def test_with_work_types_the_model_picks_an_active_one_or_none_and_anything_else_is_dropped(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    add_new_work_types(
        conn,
        [
            NewWorkType("coding", "writing code", includes=("debugging",)),
            NewWorkType("code review", "reading a change", excludes=("coding",)),
        ],
        now=NOW,
    )
    [coding] = conn.execute("SELECT id FROM work_types WHERE name = 'coding'").fetchone()
    morning.active(0, 15)
    morning.settle(15)
    answers = iter(["coding", "invented", "none"])
    model = LabellingModel(lambda window: {**label(window), "work_type": next(answers)})

    code, _, err = classify(model)

    assert code == 0, err
    [request] = model.requests
    assert label_properties(request)["work_type"]["enum"] == ["code review", "coding", "none"]
    system = request.messages[0].content.splitlines()
    types_at = system.index("Work types:") + 1
    assert system[types_at : types_at + 2] == [
        "- code review: reading a change (not: coding)",
        "- coding: writing code (includes: debugging)",
    ]
    assert [row.work_type_id for row in filter(None, labels(conn, morning))] == [
        coding,
        None,
        None,
    ]


def test_with_no_work_types_the_reply_has_no_work_type_field(
    classify: Classify, morning: History
) -> None:
    morning.active(0, 5)
    morning.settle(5)
    model = LabellingModel()

    code, _, err = classify(model)

    assert code == 0, err
    [request] = model.requests
    assert "work_type" not in label_properties(request)
    assert "Work types:" not in request.messages[0].content


def test_windows_with_no_afk_verdict_or_nothing_in_front_get_no_call(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    morning.focus(0, 5)
    morning.afk(5, 10)
    morning.active(10, 12)
    morning.afk(12, 15, afk=True)
    morning.settle(15)
    model = LabellingModel()

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [[morning.key(10)]]
    assert outcomes(conn, morning) == {
        0: WindowOutcome.UNOBSERVED,
        5: WindowOutcome.EMPTY,
        10: WindowOutcome.LABELLED,
    }
    assert stored_blocks(conn, morning) == [(10, 15, None)]


def test_running_again_over_the_same_range_makes_no_call_and_changes_no_row(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 20)
    morning.settle(20)
    code, _, err = classify(LabellingModel())
    assert code == 0, err
    before = list(conn.iterdump())

    code, out, err = classify(FakeModel())

    assert code == 0, err
    assert list(conn.iterdump()) == before
    assert out[1:] == [
        "Nothing to classify: every settled window from 2026-11-17 10:00 to 2026-11-17 10:20"
        " is decided."
    ]


def test_windows_settled_after_a_run_are_labelled_by_the_next_and_join_its_block(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 10)
    morning.settle(10)
    assert classify(LabellingModel())[0] == 0
    morning.active(10, 20)
    morning.settle(20)
    model = LabellingModel()

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [morning.key(10), morning.key(15)]
    ]
    assert stored_blocks(conn, morning) == [(0, 20, None)]


def test_nothing_is_classified_before_activitywatch_has_settled_anything(
    classify: Classify, morning: History
) -> None:
    morning.active(0, 20)

    code, out, err = classify(FakeModel())

    assert code == 0, err
    assert out[1:] == ["Nothing to classify: ActivityWatch has settled no time yet."]


Reply = Callable[[History], list[Label]]
Failure = Callable[[History], Scripted]

ASKED_AGAIN: list[Failure] = [
    lambda h: malformed(),
    lambda h: labels_reply(),
    lambda h: labels_reply(label(h.key(0)), label(h.key(5)), label(h.key(10))),
    lambda h: timed_out(),
]
ASKED_AGAIN_IDS = ["malformed", "no-labels", "extra-window", "timeout"]


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        (
            lambda h: [label(h.key(0), OTHER), label(h.key(5), PROJECT)],
            {0: WindowOutcome.FAILED, 5: WindowOutcome.LABELLED},
        ),
        (
            lambda h: [label(h.key(0), PROJECT)],
            {0: WindowOutcome.LABELLED, 5: WindowOutcome.FAILED},
        ),
        (
            lambda h: [label(h.key(0)), label(h.key(0)), label(h.key(5), PROJECT)],
            {0: WindowOutcome.FAILED, 5: WindowOutcome.LABELLED},
        ),
        (
            lambda h: [label(h.key(0), summary=" \u200b"), label(h.key(5), PROJECT)],
            {0: WindowOutcome.FAILED, 5: WindowOutcome.LABELLED},
        ),
        (
            lambda h: [label(h.key(0), PROJECT), label(h.key(5), confidence=1.5)],
            {0: WindowOutcome.LABELLED, 5: WindowOutcome.FAILED},
        ),
        (
            lambda h: [
                {**label(h.key(0), "new"), "new_project": {"name": " ", "description": "x"}},
                label(h.key(5), PROJECT),
            ],
            {0: WindowOutcome.FAILED, 5: WindowOutcome.LABELLED},
        ),
        (
            lambda h: [
                {
                    **label(h.key(0), "new", summary=""),
                    "new_project": {"name": "Side Quest", "description": "x"},
                },
                label(h.key(5), PROJECT),
            ],
            {0: WindowOutcome.FAILED, 5: WindowOutcome.LABELLED},
        ),
    ],
    ids=[
        "unlisted-project",
        "missing-window",
        "duplicated-window",
        "empty-summary",
        "confidence",
        "new-without-a-name",
        "proposal-in-a-failed-window",
    ],
)
def test_a_bad_window_in_a_valid_reply_fails_alone_and_gets_no_label(
    classify: Classify,
    conn: sqlite3.Connection,
    morning: History,
    reply: Reply,
    expected: dict[float, WindowOutcome],
) -> None:
    add_project(conn, PROJECT)
    morning.active(0, 10)
    morning.settle(10)
    model = FakeModel(labels_reply(*reply(morning)))

    code, out, err = classify(model)

    assert code == 0, err
    assert len(model.requests) == 1
    assert outcomes(conn, morning) == expected
    [good] = [minute for minute, outcome in expected.items() if outcome is WindowOutcome.LABELLED]
    assert [label is None for label in labels(conn, morning)] == [good != 0, good != 5]
    assert stored_blocks(conn, morning) == [(good, good + 5, PROJECT)]
    assert [name for (name,) in conn.execute("SELECT name FROM projects")] == [PROJECT]
    assert out[1].endswith(": 1 labelled, 1 failed")


@pytest.mark.parametrize("failure", ASKED_AGAIN, ids=ASKED_AGAIN_IDS)
def test_a_failed_batch_call_is_asked_again_and_then_one_window_at_a_time(
    classify: Classify, conn: sqlite3.Connection, morning: History, failure: Failure
) -> None:
    morning.active(0, 10)
    morning.settle(10)
    retries = [failure(morning) for _ in range(BATCH_ATTEMPTS)]
    model = FakeModel(*retries, labels_reply(label(morning.key(0))), failure(morning))

    code, out, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        *[[morning.key(0), morning.key(5)]] * BATCH_ATTEMPTS,
        [morning.key(0)],
        [morning.key(5)],
    ]
    assert attempts(conn, morning) == {0: ("labelled", 1), 5: ("failed", 1)}
    assert labels(conn, morning)[1] is None
    assert stored_blocks(conn, morning) == [(0, 5, None)]
    assert out[1].endswith("(run 1): 1 labelled, 1 failed")


def test_a_last_call_that_times_out_after_another_answered_fails_its_window_with_a_warning(
    classify: Classify, conn: sqlite3.Connection, morning: History, log_dir: Path
) -> None:
    morning.active(0, 10)
    morning.settle(10)
    retries = [malformed() for _ in range(BATCH_ATTEMPTS)]
    model = FakeModel(*retries, labels_reply(label(morning.key(0))), timed_out())

    code, _, err = classify(model)

    assert code == 0, err
    assert attempts(conn, morning) == {0: ("labelled", 1), 5: ("failed", 1)}
    timeouts = [
        (record["msg"], record["level"])
        for path in log_dir.iterdir()
        for line in path.read_text().splitlines()
        if (record := json.loads(line)).get("error") == "ModelTimeout"
    ]
    assert timeouts == [("model call timed out", "warning")]


def test_a_blank_new_project_below_the_confidence_floor_is_unassigned_not_failed(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 5)
    morning.settle(5)
    blank = {
        **label(morning.key(0), "new", confidence=MIN_CONFIDENCE - 0.2),
        "new_project": {"name": "", "description": "x"},
    }

    code, _, err = classify(FakeModel(labels_reply(blank)))

    assert code == 0, err
    assert outcomes(conn, morning) == {0: WindowOutcome.LABELLED}
    assert [label.project_id for label in filter(None, labels(conn, morning))] == [None]


def test_a_timed_out_batch_that_answers_when_asked_again_is_labelled_without_splitting(
    classify: Classify, conn: sqlite3.Connection, morning: History, log_dir: Path
) -> None:
    morning.active(0, 10)
    morning.settle(10)
    model = FakeModel(timed_out(), labels_reply(label(morning.key(0)), label(morning.key(5))))

    code, _, err = classify(model)

    assert code == 0, err
    assert len(model.requests) == 2
    assert attempts(conn, morning) == {0: ("labelled", 1), 5: ("labelled", 1)}
    assert stored_blocks(conn, morning) == [(0, 10, None)]
    [timeout] = [
        record
        for path in log_dir.iterdir()
        for line in path.read_text().splitlines()
        if (record := json.loads(line)).get("error") == "ModelTimeout"
    ]
    assert (timeout["msg"], timeout["level"]) == ("model call asked again", "info")


def test_a_cut_off_reply_goes_straight_to_one_call_per_window(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 10)
    morning.settle(10)
    model = FakeModel(
        cut_off(), labels_reply(label(morning.key(0))), labels_reply(label(morning.key(5)))
    )

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [morning.key(0), morning.key(5)],
        [morning.key(0)],
        [morning.key(5)],
    ]
    assert attempts(conn, morning) == {0: ("labelled", 1), 5: ("labelled", 1)}


def test_when_every_call_for_a_batch_times_out_the_run_ends_and_spends_no_attempt(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 10)
    morning.settle(10)
    model = FakeModel(*[timed_out() for _ in range(BATCH_ATTEMPTS + 1)])

    code, _, err = classify(model)

    assert code == 1
    assert err.splitlines()[-1] == (
        "classify failed: a model call failed (ModelTimeout); 0 of 2 windows decided, the"
        " rest left for the next run"
    )
    assert [batch_windows(request) for request in model.requests] == [
        *[[morning.key(0), morning.key(5)]] * BATCH_ATTEMPTS,
        [morning.key(0)],
    ]
    assert attempts(conn, morning) == {}


def test_a_retried_window_whose_calls_all_time_out_ends_the_run_and_keeps_its_attempts(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 10)
    morning.settle(10)
    assert classify(FakeModel(labels_reply(label(morning.key(0)))))[0] == 0
    morning.active(60, 70)
    morning.settle(70)
    model = FakeModel(*[timed_out() for _ in range(BATCH_ATTEMPTS)])

    code, _, err = classify(model)

    assert code == 1
    assert err.splitlines()[-1] == (
        "classify failed: a model call failed (ModelTimeout); 10 of 13 windows decided, the"
        " rest left for the next run"
    )
    assert [batch_windows(request) for request in model.requests] == [
        *[[morning.key(5)]] * BATCH_ATTEMPTS,
    ]
    assert attempts(conn, morning)[5] == ("failed", 1)
    assert 60 not in attempts(conn, morning)


def test_a_split_ended_by_a_failed_call_keeps_the_labels_already_paid_for(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 10)
    morning.settle(10)
    retries = [malformed() for _ in range(BATCH_ATTEMPTS)]
    model = FakeModel(*retries, labels_reply(label(morning.key(0))), rate_limited())

    code, _, err = classify(model)

    assert code == 1
    assert err.splitlines()[-1] == (
        "classify failed: a model call failed (ModelRateLimited); 1 of 2 windows decided, the"
        " rest left for the next run"
    )
    assert attempts(conn, morning) == {0: ("labelled", 1)}
    assert stored_blocks(conn, morning) == [(0, 5, None)]


def test_a_failed_window_is_retried_by_later_runs_until_its_last_attempt(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 10)
    morning.settle(10)
    empty_summary = label(morning.key(5), summary="")
    assert classify(FakeModel(labels_reply(label(morning.key(0)), empty_summary)))[0] == 0
    later = [
        FakeModel(*[malformed() for _ in range(BATCH_ATTEMPTS - 1)], timed_out()),
        FakeModel(cut_off()),
    ]
    assert len(later) == MAX_WINDOW_ATTEMPTS - 1

    for attempt, model in enumerate(later, start=2):
        assert classify(model)[0] == 0
        assert {batch_windows(request)[0] for request in model.requests} == {morning.key(5)}
        assert attempts(conn, morning) == {0: ("labelled", 1), 5: ("failed", attempt)}
    code, out, err = classify(FakeModel())

    assert code == 0, err
    assert out[1:] == [
        "Nothing to classify: every settled window from 2026-11-17 10:00 to 2026-11-17 10:10"
        " is decided."
    ]
    assert labels(conn, morning)[1] is None
    assert stored_blocks(conn, morning) == [(0, 5, None)]


def test_a_failed_window_labelled_on_a_later_run_joins_its_block(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 10)
    morning.settle(10)
    assert classify(FakeModel(labels_reply(label(morning.key(0)))))[0] == 0

    code, out, err = classify(FakeModel(labels_reply(label(morning.key(5)))))

    assert code == 0, err
    assert attempts(conn, morning) == {0: ("labelled", 1), 5: ("labelled", 2)}
    assert stored_blocks(conn, morning) == [(0, 10, None)]
    assert out[1].endswith("(run 2): 1 labelled")


def test_recording_over_a_decided_window_keeps_its_row_and_leaves_it_unwritten(
    conn: sqlite3.Connection, morning: History
) -> None:
    run_id = start_run(
        conn,
        started_at=NOW,
        range_start=morning.at(0),
        range_end=morning.at(10),
        model="m",
        digest_version=1,
    )
    labelled = WindowLabel(None, None, 0.9, "Worked on it", ())
    record_windows(
        conn,
        run_id,
        [
            DecidedWindow(morning.at(0), WindowOutcome.LABELLED, labelled),
            DecidedWindow(morning.at(5), WindowOutcome.FAILED),
        ],
        now=NOW,
    )

    again = record_windows(
        conn,
        run_id,
        [
            DecidedWindow(morning.at(0), WindowOutcome.FAILED),
            DecidedWindow(morning.at(5), WindowOutcome.LABELLED, labelled),
        ],
        now=NOW,
    )

    assert [window.start for window in again.written] == [morning.at(5)]
    assert attempts(conn, morning) == {0: ("labelled", 1), 5: ("labelled", 2)}
    assert stored_blocks(conn, morning) == [(0, 10, None)]


def test_a_model_call_that_fails_ends_the_run_and_leaves_its_windows_for_the_next(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 10)
    morning.afk(10, 15, afk=True)
    morning.settle(15)

    code, _, err = classify(FakeModel(rate_limited()))

    assert code == 1
    assert err.splitlines()[-1] == (
        "classify failed: a model call failed (ModelRateLimited); 1 of 3 windows decided, the"
        " rest left for the next run"
    )
    assert outcomes(conn, morning) == {10: WindowOutcome.AFK}
    assert classify(LabellingModel())[0] == 0
    assert stored_blocks(conn, morning) == [(0, 10, None)]


class LockedDatabaseModel(ModelClient):
    def complete(self, request: ModelRequest) -> ModelReply:
        raise sqlite3.OperationalError("database is locked")


def test_a_run_ended_by_any_other_error_is_recorded_as_failed_with_its_error(
    classify: Classify, conn: sqlite3.Connection, morning: History, log_dir: Path
) -> None:
    morning.active(0, 10)
    morning.settle(10)

    code, _, _ = classify(LockedDatabaseModel())

    assert code == 1
    assert [
        tuple(row) for row in conn.execute("SELECT status, error FROM classification_runs")
    ] == [("failed", "OperationalError")]
    [record] = [
        json.loads(line)
        for path in log_dir.iterdir()
        for line in path.read_text().splitlines()
        if "classification run" in line
    ]
    assert (record["msg"], record["level"], record["outcome"], record["error"]) == (
        "classification run finished",
        "error",
        "crashed",
        "OperationalError",
    )


def test_a_web_tab_counts_only_toward_the_browser_window_showing_it(
    conn: sqlite3.Connection, morning: History
) -> None:
    morning.afk(0, 5)
    morning.focus(0, 2, "Google Chrome", "Pull request #1 - Google Chrome")
    morning.focus(2, 5, "Cursor", "main.py")
    morning.tab(0, 5, "https://github.com/acme/api/pull/1", "Pull request #1")

    [window] = observe_windows(conn, [morning.at(0)])

    assert {app.app: app.urls for app in window.apps} == {
        "Google Chrome": (("github.com/acme/api/pull/1", 120.0),),
        "Cursor": (),
    }


def test_batches_hold_up_to_six_windows_and_break_at_a_gap_over_half_an_hour(
    classify: Classify, morning: History
) -> None:
    morning.active(0, 35)
    morning.active(70, 75)
    morning.settle(75)
    model = LabellingModel()

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [morning.key(minute) for minute in range(0, 30, 5)],
        [morning.key(30)],
        [morning.key(70)],
    ]


def late_evening_labels(window: str, history: History) -> Label:
    minute = {history.key(m): m for m in range(0, 40, 5)}[window]
    if minute == 0:
        return label(window, PROJECT, confidence=0.6, summary="first", tags=list("abcdefgh"))
    if minute == 5:
        return label(window, PROJECT, confidence=0.8, summary="second", tags=["h", "i"])
    return label(window, OTHER, summary="Planned the wedding")


def test_blocks_split_at_a_project_change_and_an_afk_window_and_cross_midnight(
    classify: Classify, timeline: RunTimeline, conn: sqlite3.Connection
) -> None:
    add_project(conn, PROJECT)
    add_project(conn, OTHER)
    evening = History(conn, LATE_EVENING)
    evening.active(0, 15)
    evening.afk(15, 20, afk=True)
    evening.active(20, 40)
    evening.settle(40)
    model = LabellingModel(lambda window: late_evening_labels(window, evening))

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [
        [evening.key(30), evening.key(35)],
        [evening.key(m) for m in (0, 5, 10, 20, 25)],
    ]
    assert stored_blocks(conn, evening) == [(0, 10, PROJECT), (10, 15, OTHER), (20, 40, OTHER)]
    code, out, err = timeline("--date", "2026-11-17")
    assert code == 0, err
    assert out[1:] == [
        "Timeline for 2026-11-17 (local time):",
        "  23:30-23:40      10m  Computer History: second",
        "  23:40-23:45       5m  Wedding: Planned the wedding",
        "  23:45-23:50       5m  AFK",
        "  23:50-00:00      10m  Wedding: Planned the wedding (until 2026-11-18 00:10)",
        "Total: labelled 25m, AFK 5m",
    ]
    code, out, err = timeline("--date", "2026-11-18")
    assert code == 0, err
    assert out[1:] == [
        "Timeline for 2026-11-18 (local time):",
        "  00:00-00:10      10m  Wedding: Planned the wedding (from 2026-11-17 23:50)",
        "Total: labelled 10m",
    ]
    code, out, err = timeline("--date", "2026-11-17", "--json")
    assert code == 0, err
    document = json.loads("\n".join(out))
    first, *_, last = document["entries"]
    assert first["tags"] == ["h", *"abcdefg"]
    assert first["summary"] == "second"
    assert last == {
        "outcome": "labelled",
        "started_at": "2026-11-18T07:50:00.000000Z",
        "ended_at": "2026-11-18T08:10:00.000000Z",
        "seconds_in_day": 600,
        "project": OTHER,
        "work_type": None,
        "summary": "Planned the wedding",
        "tags": [],
    }
    assert document["seconds"] == {"labelled": 1500, "afk": 300}


def test_timeline_shows_unassigned_blocks_and_unobserved_stretches(
    classify: Classify, timeline: RunTimeline, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 5)
    morning.focus(5, 15)
    morning.settle(15)
    assert classify(LabellingModel())[0] == 0

    code, out, err = timeline("--date", "2026-11-17")

    assert code == 0, err
    assert out[1:] == [
        "Timeline for 2026-11-17 (local time):",
        "  10:00-10:05       5m  Unassigned: Worked on it",
        "  10:05-10:15      10m  unobserved",
        "Total: labelled 5m, unobserved 10m",
    ]


def test_timeline_of_a_day_with_nothing_classified_says_so(
    timeline: RunTimeline, conn: sqlite3.Connection
) -> None:
    code, out, err = timeline()

    assert code == 0, err
    assert out[1:] == [
        "Timeline for 2026-11-18 (local time):",
        "  nothing classified on this day yet",
    ]


def test_classify_refuses_while_signals_are_behind_the_projection_version(
    classify: Classify, conn: sqlite3.Connection, morning: History
) -> None:
    morning.active(0, 10)
    morning.settle(10)
    conn.execute("UPDATE signals_projection SET version = 0")

    code, _, err = classify(FakeModel())

    assert code == 1
    assert err == (
        "classify failed: signals were projected with projection v0, before this code's v1,"
        " and may still hold secrets; run `computer-history rebuild-signals` first\n"
    )
    assert outcomes(conn, morning) == {}


def test_classify_refuses_without_an_api_key(classify: Classify, morning: History) -> None:
    morning.active(0, 10)
    morning.settle(10)

    code, _, err = classify(FakeModel(), host=FakeHost())

    assert code == 1
    assert err == "classify failed: no API key, run `classifier set-key`\n"


def test_nothing_older_than_the_horizon_is_taken(
    classify: Classify, conn: sqlite3.Connection
) -> None:
    old = History(conn, NOW - timedelta(days=15))
    old.active(0, 10)
    old.active(24 * 60, 24 * 60 + 5)
    old.settle(24 * 60 + 5)
    model = LabellingModel()

    code, _, err = classify(model)

    assert code == 0, err
    assert [batch_windows(request) for request in model.requests] == [[old.key(24 * 60)]]
