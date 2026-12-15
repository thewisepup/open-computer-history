"""The hourly classification run's lock, its failure streak and the status section that reports
on it."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from classify_history import History
from cli_output import STATUS, PinNow, RunCli, section
from fake_host import FakeHost
from fake_model import FakeModel, LabellingModel, labels_reply, timed_out

from computer_history.classify import (
    API_KEY_ACCOUNT,
    API_KEY_SERVICES,
    FAILED_RUNS_BEFORE_ALERT,
    RUN_LOCK_NAME,
    ModelCallFailed,
    ModelClient,
    ModelReply,
    ModelRequest,
    ModelUnreachable,
    RunBusy,
    SourceHealth,
    classify_health_file,
    holding_run_lock,
    hourly_run,
    read_settings,
)
from computer_history.classify import run_lock as classify_run_lock
from computer_history.classify import streak as classify_streak_module
from computer_history.classify.run import (
    BATCH_ATTEMPTS,
    MAX_BATCH_WINDOWS,
    ClassifyFailed,
    FailedAfterStart,
)
from computer_history.cli import app as cli_app
from computer_history.cli import classify as cli_classify
from computer_history.sources import ingest_health_file
from computer_history.sources.capture_spool import RecordKind
from computer_history.store import Profile
from computer_history.store.classification import (
    DecidedWindow,
    WindowOutcome,
    record_windows,
    start_run,
)

ZONE = "America/Los_Angeles"
MORNING = datetime(2026, 11, 17, 18, 0, tzinfo=UTC)
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
KEY = "sk-or-v1-" + "0123456789abcdef" * 4
FAILING = "classification failing for 3 runs. Run `computer-history status`."
RECOVERED = "classification recovered."
BUSY = "classify failed: a classification run is already going\n"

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
    """The CLI on the test database at NOW in ZONE with one host for every command, any model
    call answered by the model given."""
    local_zone(ZONE)
    pin_now(NOW)

    def go(*argv: str, model: ModelClient | None = None) -> tuple[int, list[str], str]:
        if model is not None:
            monkeypatch.setattr(cli_classify, "OpenRouterClient", lambda key: model)
        return run(cli_app.CODE_LOCATION, *argv, "--db-path", str(db_path), host=host)

    return go


@pytest.fixture
def morning(conn: sqlite3.Connection) -> History:
    history = History(conn, MORNING)
    history.active(0, 10)
    history.settle(10)
    return history


class BrokenModel(ModelClient):
    def complete(self, request: ModelRequest) -> ModelReply:
        raise RuntimeError("the client fell over")


class FakeClock:
    """A monotonic clock that only moves when the code under test sleeps."""

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def run_hourly(
    conn: sqlite3.Connection, model: ModelClient, host: FakeHost, db_path: Path
) -> object:
    """One hourly run with the default classifier settings, its client answering as model."""
    settings = read_settings(db_path.parent / "missing-config.json")

    def client_for(key: str) -> ModelClient:
        assert key == KEY
        return model

    return hourly_run(
        conn,
        host,
        client_for,
        db_path=db_path,
        profile=Profile.DEV,
        now=NOW,
        health=SourceHealth(db_path.parent / "spool"),
        horizon=settings.horizon,
        cap=settings.cap,
        text_budget=settings.text_budget,
    )


def failures(db_path: Path) -> int:
    saved, _ = classify_health_file(db_path).read()
    return 0 if saved is None else saved.consecutive_failures


def timing_out() -> FakeModel:
    """A model whose every call for a batch times out, retries included, so the run fails."""
    return FakeModel(*[timed_out() for _ in range(BATCH_ATTEMPTS + 1)])


def rejecting() -> FakeModel:
    """A model that answers every call, retries and split batches included, with no labels."""
    return FakeModel(*[labels_reply() for _ in range(BATCH_ATTEMPTS + MAX_BATCH_WINDOWS)])


def test_a_second_run_waits_a_minute_for_the_lock_then_gives_up(db_path: Path) -> None:
    clock = FakeClock()

    with holding_run_lock(db_path):
        with pytest.raises(RunBusy) as raised:
            with holding_run_lock(db_path, clock=clock, sleep=clock.sleep):
                pytest.fail("the lock was taken twice")

    assert raised.value.message == "a classification run is already going"
    assert sum(clock.slept) == 60
    assert max(clock.slept) <= 1


def test_a_second_run_goes_ahead_as_soon_as_the_first_lets_go(db_path: Path) -> None:
    clock = FakeClock()
    first = holding_run_lock(db_path)
    first.__enter__()

    def sleep(seconds: float) -> None:
        clock.sleep(seconds)
        if clock.now >= 5:
            first.__exit__(None, None, None)

    with holding_run_lock(db_path, clock=clock, sleep=sleep):
        assert clock.now == 5


@pytest.fixture
def no_lock_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(classify_run_lock, "RUN_LOCK_WAIT_SECONDS", 0)


@pytest.mark.usefixtures("no_lock_wait")
def test_classify_once_gives_up_while_another_run_holds_the_lock(
    cli: Cli, db_path: Path, morning: History, host: FakeHost
) -> None:
    with holding_run_lock(db_path):
        code, out, err = cli("classify", "--once", model=FakeModel())

    assert (code, out[1:], err) == (1, [], BUSY)
    assert classify_health_file(db_path).read() == (None, None)
    assert host.notifications == []
    assert cli("classify", "--once", model=LabellingModel())[0] == 0


@pytest.mark.usefixtures("no_lock_wait")
def test_the_lock_is_let_go_when_the_run_holding_it_is_killed(db_path: Path) -> None:
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys, time\n"
            "from pathlib import Path\n"
            "from computer_history.classify import holding_run_lock\n"
            "with holding_run_lock(Path(sys.argv[1])):\n"
            "    print('held', flush=True)\n"
            "    time.sleep(60)\n",
            str(db_path),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline() == "held\n"
        with pytest.raises(RunBusy), holding_run_lock(db_path):
            pass
        holder.kill()
        holder.wait(timeout=10)
    finally:
        holder.kill()
        if holder.stdout is not None:
            holder.stdout.close()

    with holding_run_lock(db_path):
        assert (db_path.parent / RUN_LOCK_NAME).exists()


@pytest.mark.usefixtures("no_lock_wait", "quick_busy_timeout")
def test_a_crashed_run_leaves_the_database_and_the_lock_free(
    cli: Cli, db_path: Path, morning: History
) -> None:
    code, _, err = cli("classify", "--once", model=BrokenModel())
    assert code == 1, err

    morning.active(10, 15)
    morning.settle(15)

    assert cli("classify", "--once", model=LabellingModel())[0] == 0


def test_hourly_runs_with_no_answered_call_notify_once_at_the_third(
    cli: Cli, db_path: Path, morning: History, host: FakeHost, pin_now: PinNow
) -> None:
    for hour in range(FAILED_RUNS_BEFORE_ALERT + 3):
        pin_now(NOW + timedelta(hours=hour))
        assert cli("classify", "--once", model=timing_out())[0] == 1
        assert host.notifications == ([FAILING] if hour + 1 >= FAILED_RUNS_BEFORE_ALERT else [])

    assert host.notifications == [FAILING]
    saved, _ = classify_health_file(db_path).read()
    assert saved is not None
    assert saved.consecutive_failures == FAILED_RUNS_BEFORE_ALERT + 3
    assert saved.last_error is not None
    assert saved.last_error.startswith("ClassifyFailed: a model call failed (ModelTimeout)")
    assert not ingest_health_file(db_path).path.exists()


def test_an_ok_run_ends_the_streak_and_says_so_once_it_had_notified(
    cli: Cli, db_path: Path, morning: History, host: FakeHost
) -> None:
    for _ in range(FAILED_RUNS_BEFORE_ALERT):
        cli("classify", "--once", model=timing_out())

    assert cli("classify", "--once", model=LabellingModel())[0] == 0

    assert host.notifications == [FAILING, RECOVERED]
    saved, _ = classify_health_file(db_path).read()
    assert saved is not None
    assert (saved.consecutive_failures, saved.last_success_at) == (0, NOW)


def test_a_run_whose_reply_was_rejected_is_not_a_failed_run(
    cli: Cli, db_path: Path, morning: History, host: FakeHost
) -> None:
    for _ in range(FAILED_RUNS_BEFORE_ALERT - 1):
        cli("classify", "--once", model=timing_out())

    assert cli("classify", "--once", model=rejecting())[0] == 0
    morning.active(10, 15)
    morning.settle(15)
    cli("classify", "--once", model=timing_out())

    assert host.notifications == []
    saved, _ = classify_health_file(db_path).read()
    assert saved is not None
    assert saved.consecutive_failures == 1


def test_a_crashed_run_counts_as_failed(
    cli: Cli, db_path: Path, morning: History, host: FakeHost
) -> None:
    for _ in range(FAILED_RUNS_BEFORE_ALERT):
        cli("classify", "--once", model=BrokenModel())

    assert host.notifications == [FAILING]


def test_a_run_without_the_api_key_is_not_counted(
    cli: Cli, db_path: Path, morning: History, host: FakeHost
) -> None:
    host.keychain.clear()

    assert cli("classify", "--once", model=FakeModel())[0] == 1

    assert classify_health_file(db_path).read() == (None, None)


def test_a_run_that_makes_no_call_neither_counts_nor_ends_the_streak(
    conn: sqlite3.Connection, db_path: Path, morning: History, host: FakeHost
) -> None:
    for _ in range(FAILED_RUNS_BEFORE_ALERT - 1):
        with pytest.raises(ClassifyFailed):
            run_hourly(conn, timing_out(), host, db_path)
    run_id = start_run(
        conn,
        started_at=NOW,
        range_start=MORNING,
        range_end=morning.at(10),
        model="a model",
        digest_version=1,
    )
    record_windows(
        conn,
        run_id,
        [DecidedWindow(morning.at(m), WindowOutcome.AFK) for m in (0, 5)],
        now=NOW,
    )

    assert run_hourly(conn, FakeModel(), host, db_path) is not None
    assert failures(db_path) == FAILED_RUNS_BEFORE_ALERT - 1

    morning.active(10, 15)
    morning.settle(15)
    with pytest.raises(ClassifyFailed):
        run_hourly(conn, timing_out(), host, db_path)
    assert host.notifications == [FAILING]


class AnswersOnceThenTimesOut(ModelClient):
    def __init__(self) -> None:
        self.labelling = LabellingModel()

    def complete(self, request: ModelRequest) -> ModelReply:
        if self.labelling.requests:
            raise timed_out()
        return self.labelling.complete(request)


def unreachable() -> FakeModel:
    return FakeModel(
        *[ModelUnreachable("could not reach OpenRouter: no route to host")] * (BATCH_ATTEMPTS + 1)
    )


def unauthorized() -> FakeModel:
    return FakeModel(ModelCallFailed("OpenRouter answered 401: No auth credentials found"))


@pytest.mark.parametrize(
    ("model", "raised", "failed_runs"),
    [
        (timing_out, FailedAfterStart, FAILED_RUNS_BEFORE_ALERT - 1),
        (unreachable, FailedAfterStart, FAILED_RUNS_BEFORE_ALERT - 1),
        (AnswersOnceThenTimesOut, FailedAfterStart, 0),
        (unauthorized, ClassifyFailed, FAILED_RUNS_BEFORE_ALERT),
    ],
    ids=["timed-out", "unreachable", "a-call-answered", "unauthorized"],
)
def test_only_a_network_failure_in_the_first_minutes_after_a_wake_is_spared_the_streak(
    conn: sqlite3.Connection,
    db_path: Path,
    host: FakeHost,
    model: Callable[[], ModelClient],
    raised: type[ClassifyFailed],
    failed_runs: int,
) -> None:
    streak = classify_streak_module.classify_streak(db_path, lambda alert: None)
    for _ in range(FAILED_RUNS_BEFORE_ALERT - 1):
        streak.failed(NOW, "ClassifyFailed: a model call failed (ModelTimeout)")
    woken = History(conn, NOW - timedelta(hours=1))
    woken.active(0, 10)
    woken.active(45, 55)
    woken.moment(57, RecordKind.WOKE)
    woken.ingested = NOW
    woken.settle(55)

    with pytest.raises(ClassifyFailed) as failed:
        run_hourly(conn, model(), host, db_path)

    assert failed.type is raised
    assert failures(db_path) == failed_runs
    assert host.notifications == ([FAILING] if failed_runs >= FAILED_RUNS_BEFORE_ALERT else [])


@pytest.fixture
def status(run: RunCli, db_path: Path, host: FakeHost) -> Callable[..., list[str]]:
    def go(*flags: str) -> list[str]:
        code, out, err = run(
            cli_app.CODE_LOCATION, *STATUS, *flags, "--db-path", str(db_path), host=host
        )
        assert code == 0, err
        return out

    return go


def fail_window_for_good(conn: sqlite3.Connection, start: datetime) -> None:
    conn.execute(
        "INSERT INTO classification_windows (window_start, run_id, outcome, attempts)"
        " VALUES (?, 1, 'failed', 3)",
        (start.strftime("%Y-%m-%dT%H:%M:%S.000000Z"),),
    )


def test_status_shows_the_last_run_how_far_time_is_classified_and_what_failed(
    cli: Cli,
    conn: sqlite3.Connection,
    morning: History,
    status: Callable[..., list[str]],
) -> None:
    assert cli("classify", "--once", model=LabellingModel())[0] == 0
    fail_window_for_good(conn, datetime(2026, 11, 16, 18, 35, tzinfo=UTC))
    morning.active(10, 25)
    morning.settle(25)
    assert cli("classify", "--once", model=timing_out())[0] == 1

    assert section(status(), "Classification:") == [
        f'  api key       set (Keychain entry "{API_KEY_SERVICES[Profile.DEV]}")',
        "  last run      2026-11-18 04:00 (0s ago): failed (ModelTimeout), 0 windows, $0.0014",
        "  classified    up to 2026-11-17 10:10, 3 windows (15m) still to do",
        "  failed        1 window failed after 3 attempts (oldest 2026-11-16 10:35), see"
        " `computer-history classify inspect --window <time>`",
        "  FAILING       1 run in a row since 2026-11-18 04:00: ClassifyFailed: a model call"
        " failed (ModelTimeout); 0 of 3 windows decided, the rest left for the next run",
        "  work types    none yet, suggestions after a few hours of activity",
        "  spend         $0.00 today of $2.00, $0.00 this month of $20.00",
    ]


def test_status_before_any_run_says_nothing_is_classified_yet(
    cli: Cli, morning: History, status: Callable[..., list[str]]
) -> None:
    assert section(status(), "Classification:")[1:3] == [
        "  last run      never",
        "  classified    nothing yet, 2 windows (10m) still to do",
    ]


def test_status_json_carries_the_classification_frontier(
    cli: Cli, morning: History, status: Callable[..., list[str]]
) -> None:
    assert cli("classify", "--once", model=LabellingModel())[0] == 0

    classification = json.loads("\n".join(status("--json")))["classification"]

    assert classification["frontier"]["classified_until"] == "2026-11-17T18:10:00+00:00"
    assert classification["frontier"]["backlog"] == 0
    assert classification["frontier"]["failed"] is None
    assert classification["frontier"]["last_run"]["status"] == "completed"
    assert classification["streak"]["consecutive_failures"] == 0


def test_classify_once_with_no_folder_for_the_database_says_there_is_none(
    run: RunCli, tmp_path: Path, host: FakeHost
) -> None:
    missing = tmp_path / "nowhere" / "history.db"

    code, _, err = run(
        cli_app.CODE_LOCATION, "classify", "--once", "--db-path", str(missing), host=host
    )

    assert code == 1
    assert f"no database at {missing}" in err
    assert not missing.parent.exists()


def test_a_run_that_cannot_be_counted_still_fails_with_its_own_error(
    cli: Cli,
    db_path: Path,
    morning: History,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken(*_: object) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(classify_streak_module, "run_call_counts", broken)

    code, _, err = cli("classify", "--once", model=timing_out())

    assert code == 1
    assert "a model call failed (ModelTimeout)" in err
    assert "disk I/O error" not in err.splitlines()[-1]
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
        "classification run not counted"
    ]
    assert classify_health_file(db_path).read() == (None, None)


def test_status_says_when_all_settled_time_is_older_than_the_horizon(
    cli: Cli, conn: sqlite3.Connection, status: Callable[..., list[str]]
) -> None:
    long_ago = History(conn, NOW - timedelta(days=20))
    long_ago.active(0, 10)
    long_ago.settle(10)

    assert section(status(), "Classification:")[2] == (
        "  classified    nothing to do: all settled time is older than the classification horizon"
    )
