from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from cli_output import STATUS, PinNow, RunCli, section
from fake_host import FakeHost

from computer_history.classify import MAX_PROMPT_LINE_LENGTH, add_new_work_types
from computer_history.classify import work_types as classify_work_types
from computer_history.cli import app as cli_app
from computer_history.store import (
    CLASSIFICATION_WINDOW,
    DecidedWindow,
    NewWorkType,
    WindowLabel,
    WindowOutcome,
    record_windows,
    start_run,
)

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

    monkeypatch.setattr(classify_work_types, "work_type_names", stale_names)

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

    assert classification_section(run, db_path)[1:] == [
        "  last run      never",
        NOTHING_SETTLED,
        "  bootstrap     re-label queued, starts at the next run",
        "  work types    1 active (`computer-history work-types list`)",
        NOTHING_SPENT,
    ]
