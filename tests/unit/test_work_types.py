from __future__ import annotations

import json
import shlex
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from classify_history import KEYED_HOST, PROJECT, ZONE, History, add_project
from cli_output import STATUS, PinNow, RunCli, section
from fake_host import FakeHost
from fake_model import DEFAULT_COST, FakeModel, malformed, reply

from computer_history.classify import (
    MAX_PROMPT_LINE_LENGTH,
    ModelClient,
    ModelReply,
    SpendCap,
    add_new_work_types,
    current_cap,
    spend,
)
from computer_history.classify import work_types as classify_work_types
from computer_history.classify.prompt import MAX_BATCH_WINDOWS
from computer_history.classify.spend import call_estimate
from computer_history.cli import app as cli_app
from computer_history.cli import work_types as cli_work_types
from computer_history.store.classification import (
    CLASSIFICATION_WINDOW,
    DecidedWindow,
    NewWorkType,
    RunStatus,
    RunTotals,
    WindowLabel,
    WindowOutcome,
    blocks_between,
    finish_run,
    record_windows,
    start_run,
)
from computer_history.store.classification import work_types as store_work_types

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
NO_TYPES_YET = "  work types    none yet, suggestions after a few hours of activity"
RUN_SUGGEST = (
    "  work types    none yet. Run `computer-history work-types suggest` to get candidates"
    " from your activity."
)

RunWorkTypes = Callable[..., tuple[int, list[str], str]]


@pytest.fixture
def work_types(run: RunCli, db_path: Path, conn: sqlite3.Connection) -> RunWorkTypes:
    def go(*argv: str) -> tuple[int, list[str], str]:
        return run(cli_app.CODE_LOCATION, "work-types", *argv, "--db-path", str(db_path))

    return go


def stored(conn: sqlite3.Connection) -> list[tuple[str, str, str | None, str | None]]:
    return [
        tuple(row)
        for row in conn.execute('SELECT name, definition, includes, "not" FROM work_types')
    ]


def test_add_takes_several_types_in_one_command_and_list_shows_them(
    work_types: RunWorkTypes,
) -> None:
    code, out, err = work_types(
        "add",
        "--type",
        "Coding",
        "--definition",
        "writing, changing or debugging code",
        "--includes",
        "programming, debugging",
        "--type",
        "code review",
        "--definition",
        "reading someone else's change",
        "--not",
        "coding",
    )
    assert code == 0, err
    assert out[1:] == [
        "Added 2 work types: coding, code review",
        "Bootstrap re-label of all history: 0 windows, about $0.00, 0 days at the spend cap.",
        "Queued: it starts at the next classification run.",
    ]

    code, out, err = work_types("list")

    assert code == 0, err
    assert out[1:] == [
        "Work types (2 active):",
        "  code review: reading someone else's change",
        "    not: coding",
        "  coding: writing, changing or debugging code",
        "    includes: programming, debugging",
    ]


def test_list_with_no_types_says_how_to_add_one(work_types: RunWorkTypes) -> None:
    code, out, err = work_types("list")

    assert code == 0, err
    assert out[1:] == [
        "No work types yet: add some with `computer-history work-types add --type NAME"
        ' --definition "..."`.'
    ]


@pytest.mark.parametrize(
    ("argv", "message"),
    [
        (
            ("--type", "Code-Review", "--definition", "again"),
            '"code-review" is already the work type "code review"',
        ),
        (
            ("--type", "writing", "--definition", "a", "--type", "Writing", "--definition", "b"),
            '"writing" is given twice',
        ),
        (
            ("--type", "writing", "--definition", "prose", "--not", "meetings"),
            '"writing" says not "meetings", which is not a work type',
        ),
        (
            ("--type", "writing", "--definition", "prose", "--not", "writing"),
            '"writing" says not itself',
        ),
        (("--type", "deep focused solo work", "--definition", "x"), "has 4 words"),
        (("--type", "writing!", "--definition", "x"), "may hold only letters"),
        (("--type", "writing"), '"writing" needs a definition'),
        (("--type", "writing", "--definition", "two\nlines"), "must be one line"),
    ],
    ids=[
        "taken-by-match-key",
        "twice-in-one-command",
        "unknown-not",
        "not-itself",
        "four-words",
        "punctuation",
        "no-definition",
        "two-lines",
    ],
)
def test_add_refuses_every_type_when_one_is_invalid(
    work_types: RunWorkTypes, conn: sqlite3.Connection, argv: tuple[str, ...], message: str
) -> None:
    assert work_types("add", "--type", "code review", "--definition", "reading")[0] == 0
    before = stored(conn)

    code, _, err = work_types("add", "--type", "drafting", "--definition", "x", *argv)

    assert code == 1
    assert err.startswith("work-types add failed: ")
    assert message in err
    assert stored(conn) == before


def test_a_type_whose_prompt_line_is_too_long_is_refused_with_its_length(
    work_types: RunWorkTypes, conn: sqlite3.Connection
) -> None:
    fits = "x" * (MAX_PROMPT_LINE_LENGTH - len("- writing: "))
    assert work_types("add", "--type", "editing", "--definition", fits[1:] + "y")[0] == 0

    code, _, err = work_types("add", "--type", "writing", "--definition", fits + "y")

    assert code == 1
    assert f"is {MAX_PROMPT_LINE_LENGTH + 1} characters, over the {MAX_PROMPT_LINE_LENGTH}" in err
    assert [row[0] for row in stored(conn)] == ["editing"]


def test_a_field_before_any_type_is_a_usage_error(work_types: RunWorkTypes) -> None:
    with pytest.raises(SystemExit) as exited:
        work_types("add", "--definition", "x", "--type", "writing")

    assert exited.value.code == 2


def test_a_name_taken_after_the_check_is_refused_and_nothing_is_stored(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn.execute(
        "INSERT INTO work_types (name, match_key, definition, status, created_at)"
        " VALUES ('coding', 'coding', 'writing code', 'archived', '2026-11-01T00:00:00Z')"
    )
    checked_in_transaction: list[bool] = []

    def stale_names(read: sqlite3.Connection) -> dict[str, str]:
        checked_in_transaction.append(read.in_transaction)
        return {}

    monkeypatch.setattr(store_work_types, "work_type_names", stale_names)

    with pytest.raises(classify_work_types.WorkTypeRefused, match="added meanwhile"):
        add_new_work_types(
            conn, [NewWorkType("drafting", "x"), NewWorkType("coding", "y")], now=NOW
        )

    assert checked_in_transaction == [True]
    assert [row[0] for row in stored(conn)] == ["coding"]


def label_windows(conn: sqlite3.Connection, count: int, *, end: datetime) -> None:
    start = end - CLASSIFICATION_WINDOW * count
    run_id = start_run(
        conn, started_at=end, range_start=start, range_end=end, model="fake", digest_version=1
    )
    windows = [
        DecidedWindow(
            start + CLASSIFICATION_WINDOW * i,
            WindowOutcome.LABELLED,
            WindowLabel(None, None, 0.9, "Worked on it", ()),
        )
        for i in range(count)
    ]
    record_windows(conn, run_id, windows, now=end)


def classification_section(run: RunCli, db_path: Path) -> list[str]:
    code, out, err = run(cli_app.CODE_LOCATION, *STATUS, "--db-path", str(db_path), host=FakeHost())
    assert code == 0, err
    return section(out, "Classification:")


def work_types_line(run: RunCli, db_path: Path) -> str:
    [line] = [
        line for line in classification_section(run, db_path) if line.startswith("  work types")
    ]
    return line


FOUR_HOURS = 4 * 12


RAN_NOW = "  last run      2026-11-18 04:00 (0s ago): running, 0 windows, $0.0000"
RAN_A_WEEK_AGO = "  last run      2026-11-11 03:55 (7d 5m ago): running, 0 windows, $0.0000"
NOTHING_SETTLED = "  classified    nothing yet: ActivityWatch has settled no whole window"
NOTHING_SPENT = "  spend         $0.00 today of $2.00, $0.00 this month of $20.00"


@pytest.mark.parametrize(
    ("windows", "end", "ran", "line"),
    [
        (FOUR_HOURS - 1, NOW, RAN_NOW, NO_TYPES_YET),
        (FOUR_HOURS, NOW - timedelta(days=7, minutes=5), RAN_A_WEEK_AGO, NO_TYPES_YET),
        (FOUR_HOURS, NOW, RAN_NOW, RUN_SUGGEST),
    ],
    ids=["under-four-hours", "four-hours-over-a-week-ago", "four-hours-this-week"],
)
def test_status_nudges_toward_work_types_while_none_exist(
    run: RunCli,
    db_path: Path,
    conn: sqlite3.Connection,
    pin_now: PinNow,
    local_zone: Callable[[str], None],
    windows: int,
    end: datetime,
    ran: str,
    line: str,
) -> None:
    local_zone("America/Los_Angeles")
    pin_now(NOW)
    label_windows(conn, windows, end=end)

    assert classification_section(run, db_path)[1:] == [ran, NOTHING_SETTLED, line, NOTHING_SPENT]


def test_status_counts_the_work_types_once_some_exist(
    run: RunCli, db_path: Path, work_types: RunWorkTypes, pin_now: PinNow
) -> None:
    pin_now(NOW)
    assert work_types("add", "--type", "coding", "--definition", "writing code")[0] == 0

    assert "  work types    1 active (`computer-history work-types list`)" in (
        classification_section(run, db_path)
    )


WEEK_START = NOW - timedelta(days=6)
SPEC = "Wrote the spend cap section of the spec"
TOAST = "Drafted the wedding toast"
REVIEW = "Reviewed the digest pull request"
EMAIL = "Answered email from the venue"
PLAN = "Planned the week's tickets"
OLD = "Sorted the receipts"

RunSuggest = Callable[..., tuple[int, list[str], str]]


def labelled_block(
    conn: sqlite3.Connection,
    hours_in: float,
    windows: int,
    summary: str | None,
    *,
    project_id: int | None = None,
    work_type_id: int | None = None,
) -> None:
    """A block of labelled windows starting the hours after the start of the week."""
    start = WEEK_START + timedelta(hours=hours_in)
    end = start + CLASSIFICATION_WINDOW * windows
    run_id = start_run(
        conn, started_at=end, range_start=start, range_end=end, model="fake", digest_version=1
    )
    label = WindowLabel(project_id, work_type_id, 0.9, summary or "", ())
    windows_labelled = [
        DecidedWindow(start + CLASSIFICATION_WINDOW * i, WindowOutcome.LABELLED, label)
        for i in range(windows)
    ]
    record_windows(conn, run_id, windows_labelled, now=end)


def block_ids(conn: sqlite3.Connection) -> dict[str, int]:
    return {b.summary or "": b.id for b in blocks_between(conn, NOW - timedelta(days=7), NOW)}


def type_id(conn: sqlite3.Connection, name: str) -> int:
    return conn.execute("SELECT id FROM work_types WHERE name = ?", (name,)).fetchone()[0]


def candidate(
    name: str,
    blocks: list[int],
    *,
    kind: str = "new",
    definition: str = "",
    includes: tuple[str, ...] = (),
    excludes: tuple[str, ...] = (),
) -> dict[str, object]:
    return {
        "kind": kind,
        "name": name,
        "definition": definition or f"time spent on {name}",
        "includes": list(includes),
        "not": list(excludes),
        "blocks": blocks,
    }


def suggestions_reply(*candidates: dict[str, object], cost: float = DEFAULT_COST) -> ModelReply:
    return reply(json.dumps({"candidates": list(candidates)}), cost=cost)


@pytest.fixture
def suggest(
    run: RunCli,
    db_path: Path,
    conn: sqlite3.Connection,
    pin_now: PinNow,
    local_zone: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
) -> RunSuggest:
    """work-types suggest at NOW with a stored API key, any call answered by the model given."""
    local_zone(ZONE)
    pin_now(NOW)

    def go(model: ModelClient, *argv: str) -> tuple[int, list[str], str]:
        monkeypatch.setattr(cli_work_types, "OpenRouterClient", lambda key: model)
        return run(
            cli_app.CODE_LOCATION,
            "work-types",
            "suggest",
            *argv,
            "--db-path",
            str(db_path),
            host=FakeHost(keychain=KEYED_HOST),
        )

    return go


@pytest.fixture
def a_week(conn: sqlite3.Connection) -> dict[str, int]:
    """Five hours of blocks this week, two hours of them for a project, in Cursor and on
    GitHub."""
    project = add_project(conn, PROJECT)
    history = History(conn, WEEK_START)
    history.focus(0, 120, app="Cursor")
    history.tab(0, 60, "https://github.com/acme/api/pull/1")
    labelled_block(conn, 0, 24, SPEC, project_id=project)
    labelled_block(conn, 3, 12, TOAST)
    labelled_block(conn, 5, 18, REVIEW)
    labelled_block(conn, 8, 6, EMAIL)
    conn.execute(
        "INSERT INTO work_types (name, match_key, definition, status, created_at)"
        " VALUES ('gaming', 'gaming', 'playing games', 'archived', '2026-11-01T00:00:00Z')"
    )
    return block_ids(conn)


def week_reply(ids: dict[str, int]) -> ModelReply:
    return suggestions_reply(
        candidate(PROJECT.lower(), [ids[SPEC]]),
        candidate(
            "Writing",
            [ids[SPEC], ids[TOAST], ids[SPEC]],
            definition="prose written for other people",
            includes=("docs, prose", "drafting"),
            excludes=("code review", "gaming"),
        ),
        candidate(
            "code review",
            [ids[REVIEW], ids[SPEC], 999_999],
            definition="-reading someone else's change",
        ),
        candidate("email", [ids[EMAIL]]),
        candidate("cursor", [ids[REVIEW]]),
        candidate("GitHub", [ids[REVIEW]]),
        candidate("Gaming", [ids[EMAIL]]),
        {"kind": "new", "name": "no blocks"},
    )


WRITING_ADD = (
    "computer-history work-types add --type=writing '--definition=prose written for other"
    " people' '--includes=docs prose, drafting'"
)
REVIEW_ADD = (
    "computer-history work-types add '--type=code review'"
    " '--definition=-reading someone else'\"'\"'s change'"
)


def test_suggest_shows_code_counted_hours_and_examples_and_leaves_out_the_rest(
    suggest: RunSuggest, a_week: dict[str, int], conn: sqlite3.Connection
) -> None:
    model = FakeModel(week_reply(a_week))

    code, out, err = suggest(model)

    assert code == 0, err
    assert out[1:] == [
        "Work-type suggestions from 5h classified in the last 7 days (4 blocks), run 5,"
        f" ${DEFAULT_COST:.4f}:",
        "",
        "  writing (3h): prose written for other people",
        f"    e.g. {SPEC}; {TOAST}",
        f"    {WRITING_ADD}",
        "",
        "  code review (1h 30m): -reading someone else's change",
        f"    e.g. {REVIEW}",
        f"    {REVIEW_ADD}",
        "",
        "Left out: 1 a project, 1 an app, 1 a website, 1 an existing or archived work type,"
        " 1 breaks the work-type rules, 1 under an hour.",
        "Nothing is stored until you run an add line.",
    ]
    assert len(model.requests) == 1
    assert [row[0] for row in stored(conn)] == ["gaming"]


def test_each_suggested_add_line_adds_its_type(
    suggest: RunSuggest, a_week: dict[str, int], work_types: RunWorkTypes
) -> None:
    _, out, _ = suggest(FakeModel(week_reply(a_week)))
    lines = [line.strip() for line in out if line.strip().startswith("computer-history ")]

    for line in lines:
        assert work_types(*shlex.split(line)[2:])[0] == 0

    assert work_types("list")[1][1:] == [
        "Work types (2 active):",
        "  code review: -reading someone else's change",
        "  writing: prose written for other people",
        "    includes: docs prose, drafting",
    ]


def test_suggest_json_returns_the_same_suggestions(
    suggest: RunSuggest, a_week: dict[str, int]
) -> None:
    code, out, err = suggest(FakeModel(week_reply(a_week)), "--json")

    assert code == 0, err
    found = json.loads("\n".join(out[1:]))
    assert found["suggestions"] == [
        {
            "kind": "new",
            "name": "writing",
            "definition": "prose written for other people",
            "includes": ["docs prose", "drafting"],
            "not": [],
            "hours": 3.0,
            "examples": [SPEC, TOAST],
            "command": WRITING_ADD,
        },
        {
            "kind": "new",
            "name": "code review",
            "definition": "-reading someone else's change",
            "includes": [],
            "not": [],
            "hours": 1.5,
            "examples": [REVIEW],
            "command": REVIEW_ADD,
        },
    ]
    assert found["left_out"] == {
        "project": 1,
        "app": 1,
        "website": 1,
        "work-type": 1,
        "invalid": 1,
        "under-an-hour": 1,
    }
    assert (found["untyped_only"], found["blocks"], found["hours_read"]) == (False, 4, 5.0)


def test_a_suggestion_is_its_own_kind_of_run_beside_classification(
    suggest: RunSuggest,
    a_week: dict[str, int],
    run: RunCli,
    db_path: Path,
    conn: sqlite3.Connection,
) -> None:
    before = call_estimate(conn, MAX_BATCH_WINDOWS, NOW)
    assert suggest(FakeModel(malformed(cost=0.25)))[0] == 1

    code, out, err = run(cli_app.CODE_LOCATION, "classify", "runs", "--db-path", str(db_path))

    assert code == 0, err
    assert out[2] == (
        "  run 5  2026-11-18 04:00  failed (not-json)  work-type suggestion  1 call, 1 failed"
        "  $0.2500"
    )
    assert classification_section(run, db_path)[1] == (
        "  last run      2026-11-12 12:30 (5d 15h ago): running, 0 windows, $0.0000"
    )
    assert call_estimate(conn, MAX_BATCH_WINDOWS, NOW) == before
    assert spend(conn, NOW).today_usd == 0.25


def test_suggest_refuses_under_four_classified_hours_without_a_call(
    suggest: RunSuggest, conn: sqlite3.Connection
) -> None:
    labelled_block(conn, 0, FOUR_HOURS - 1, SPEC)
    labelled_block(conn, -24 * 2, 12, TOAST)
    runs = conn.execute("SELECT COUNT(*) FROM classification_runs").fetchone()

    code, _, err = suggest(FakeModel())

    assert code == 1
    assert err.strip() == (
        "work-types suggest failed: not enough activity yet: 3h 55m classified in the last 7"
        " days, suggestions need 4h"
    )
    assert conn.execute("SELECT COUNT(*) FROM classification_runs").fetchone() == runs


def test_suggest_refuses_at_the_spend_cap_without_a_call(
    suggest: RunSuggest, a_week: dict[str, int], conn: sqlite3.Connection
) -> None:
    spent(conn, 2.0)

    code, _, err = suggest(FakeModel())

    assert code == 1
    assert err.strip() == (
        "work-types suggest failed: capped: the daily spend cap is reached until 2026-11-19 00:00"
    )


def test_suggest_prices_its_own_request_so_a_week_of_blocks_cannot_overshoot_the_cap(
    suggest: RunSuggest, a_week: dict[str, int], conn: sqlite3.Connection
) -> None:
    spent(conn, 1.0, windows=1000, tokens=1000)
    assert current_cap(conn, SpendCap(2.0, 20.0), NOW) is None

    code, _, err = suggest(FakeModel())

    assert code == 1
    assert "capped: the daily spend cap is reached" in err


def spent(conn: sqlite3.Connection, cost: float, *, windows: int = 0, tokens: int = 0) -> None:
    """A classification run today that cost that much, sending the windows and tokens."""
    run_id = start_run(
        conn, started_at=NOW, range_start=NOW, range_end=NOW, model="fake", digest_version=1
    )
    finish_run(
        conn,
        run_id,
        finished_at=NOW,
        status=RunStatus.COMPLETED,
        totals=RunTotals({WindowOutcome.LABELLED: windows}, tokens, 0, cost),
    )


def test_with_types_suggest_reads_untyped_blocks_and_widens_with_filtered_includes(
    suggest: RunSuggest, work_types: RunWorkTypes, conn: sqlite3.Connection
) -> None:
    added = work_types(
        "add",
        "--type",
        "coding",
        "--definition",
        "writing code",
        "--type",
        "admin",
        "--definition",
        "running errands",
        "--includes",
        "errands",
        "--type",
        "filing",
        "--definition",
        "paperwork",
    )
    assert added[0] == 0
    conn.execute("UPDATE work_types SET status = 'archived' WHERE name = 'filing'")
    add_project(conn, PROJECT)
    labelled_block(conn, 0, FOUR_HOURS, REVIEW, work_type_id=type_id(conn, "coding"))
    labelled_block(conn, 5, 12, EMAIL)
    labelled_block(conn, 7, 12, PLAN)
    labelled_block(conn, 9, 6, OLD, work_type_id=type_id(conn, "filing"))
    labelled_block(conn, 10, 12, None)
    ids = block_ids(conn)
    model = FakeModel(
        suggestions_reply(
            candidate(
                "Admin",
                [ids[EMAIL], ids[OLD]],
                kind="widen",
                includes=("email", "Errands", PROJECT, "coding"),
            ),
            candidate("planning", [ids[PLAN], ids[REVIEW]]),
            candidate("meetings", [], kind="widen", includes=("calls",)),
            candidate("coding", [ids[""]], kind="widen", includes=("x" * 300,)),
            candidate("idle", [ids[""]]),
        )
    )

    code, out, err = suggest(model)

    assert code == 0, err
    assert out[1:] == [
        "Work-type suggestions from 3h 30m of the last 7 days that fits no work type"
        f" (4 blocks), run 6, ${DEFAULT_COST:.4f}:",
        "",
        '  widen "admin" (1h 30m): add to its includes',
        "    email",
        f"    e.g. {EMAIL}; {OLD}",
        "",
        "  idle (1h): time spent on idle",
        "    computer-history work-types add --type=idle '--definition=time spent on idle'",
        "",
        "  planning (1h): time spent on planning",
        f"    e.g. {PLAN}",
        "    computer-history work-types add --type=planning '--definition=time spent on planning'",
        "",
        "Left out: 2 breaks the work-type rules.",
        "Nothing is stored until you run an add line.",
    ]
    sent = "\n".join(message.content for message in model.requests[0].messages)
    assert all(summary in sent for summary in (EMAIL, PLAN, OLD))
    assert REVIEW not in sent


def test_status_nudges_toward_suggest_when_over_a_fifth_of_the_week_has_no_type(
    run: RunCli,
    db_path: Path,
    conn: sqlite3.Connection,
    work_types: RunWorkTypes,
    pin_now: PinNow,
    local_zone: Callable[[str], None],
) -> None:
    local_zone(ZONE)
    pin_now(NOW)
    assert work_types("add", "--type", "coding", "--definition", "writing code")[0] == 0
    labelled_block(conn, 0, FOUR_HOURS, REVIEW, work_type_id=type_id(conn, "coding"))
    labelled_block(conn, 5, 12, EMAIL)
    assert work_types_line(run, db_path) == (
        "  work types    1 active (`computer-history work-types list`)"
    )

    labelled_block(conn, 7, 1, PLAN)

    assert work_types_line(run, db_path) == (
        "  work types    1 active, but over 20% of the last 7 days fits none. Run"
        " `computer-history work-types suggest` for new types or wider ones."
    )
