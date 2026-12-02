"""scripts/waiting-on-you: the digest issue's list of one-way pull requests waiting for Brandon."""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scripts.script_import import SCRIPTS, import_script

waiting_on_you = import_script("waiting-on-you")
NOW = datetime(2026, 12, 10, 14, 17, tzinfo=UTC)
INTRO = "Once a day, the digest job comments here."


def box(decide: str = "Should the spool keep files a day?", call: str = "approve") -> str:
    return (
        "> \U0001f6aa **Needs your OK: one-way (spool deletion)**\n"
        f"> - **Decide:** {decide}\n"
        "> - **Why you should care:** captured text could vanish.\n"
        "> - **If wrong:** gaps in the day.\n"
        f"> - **My call:** {call} — the tests cover it.\n"
        "> - **Undo:** revert.\n\n## What this does\n"
    )


def pr(number: int, body: str, since: str = "2026-12-09T14:00:00Z") -> dict[str, object]:
    return {"number": number, "body": body, "since": since, "created_at": "2026-12-01T00:00:00Z"}


def run(prs: list[dict[str, object]], body: str, now: datetime = NOW) -> tuple[str, str]:
    new_body, comment = waiting_on_you.queue(prs, body, now)
    return new_body, comment


def listed(body: str) -> list[str]:
    start, end = body.index(waiting_on_you.START), body.index(waiting_on_you.END)
    return body[start + len(waiting_on_you.START) : end].strip().splitlines()


def test_an_empty_queue_says_so_and_mentions_nobody() -> None:
    body, comment = run([], INTRO)

    assert body.startswith(f"{INTRO}\n\n{waiting_on_you.HEADING}\n")
    assert listed(body) == ["Nothing waits for your `one-way-ok`."]
    assert comment == ""


def test_each_waiting_pull_request_gets_one_line_with_its_question_and_call() -> None:
    body, _ = run([pr(12, box(call="hold")), pr(9, box()), pr(15, "## What this does\n")], INTRO)

    assert listed(body) == [
        "- #9 — Should the spool keep files a day? — My call: approve — waiting 1d",
        "- #12 — Should the spool keep files a day? — My call: hold — waiting 1d",
        "- #15 — no decision box — My call: none — waiting 1d",
    ]


def test_the_list_is_rewritten_in_place_and_the_rest_of_the_body_kept() -> None:
    first, _ = run([pr(9, box())], f"{INTRO}\n")
    second, _ = run([pr(9, box())], first)
    emptied, _ = run([], second)

    assert second == first
    assert emptied.count(waiting_on_you.HEADING) == 1
    assert emptied.startswith(INTRO)
    assert listed(emptied) == ["Nothing waits for your `one-way-ok`."]


def test_a_new_hold_call_mentions_brandon_once() -> None:
    body, comment = run([pr(12, box(call="hold"))], INTRO)
    again, quiet = run([pr(12, box(call="hold"))], body)

    assert comment == (
        "@thewisepup waiting on your `one-way-ok`:\n"
        "- #12 (held) — Should the spool keep files a day?\n"
    )
    assert quiet == ""
    assert again == body


def test_a_pull_request_waiting_over_two_days_mentions_brandon_once() -> None:
    since = "2026-12-08T14:00:00Z"
    _, early = run([pr(9, box(), since)], INTRO, datetime(2026, 12, 10, 13, 0, tzinfo=UTC))
    body, late = run([pr(9, box(), since)], INTRO)
    _, next_day = run([pr(9, box(), since)], body, datetime(2026, 12, 11, 14, 17, tzinfo=UTC))

    assert early == ""
    assert late.splitlines()[1] == "- #9 (waiting 2d) — Should the spool keep files a day?"
    assert next_day == ""


def test_a_pull_request_that_leaves_the_queue_is_forgotten() -> None:
    body, _ = run([pr(12, box(call="hold"))], INTRO)
    left, _ = run([], body)
    _, back = run([pr(12, box(call="hold"))], left)

    assert "12:hold" in body and "12:hold" not in left
    assert "#12 (held)" in back


def test_brandons_own_notes_around_the_list_are_kept() -> None:
    body, _ = run([pr(9, box())], INTRO)
    noted = f"{body}\nNotes: ask about #9 on Friday.\n"
    again, _ = run([pr(9, box()), pr(12, box())], noted)

    assert again.startswith(INTRO)
    assert "Notes: ask about #9 on Friday." in again
    assert len(listed(again)) == 2


def test_broken_markers_stop_the_rewrite() -> None:
    body, _ = run([pr(9, box())], INTRO)
    broken = body.replace(waiting_on_you.END, "") + "\nNotes.\n"

    with pytest.raises(ValueError, match="markers are broken"):
        run([pr(9, box())], broken)


def test_pull_request_text_cannot_mention_link_or_break_the_markers() -> None:
    decide = "Ping @someone? `code` [x](http://e) --> <!-- waiting-on-you:end --> | " + "y" * 200
    body, comment = run([pr(12, box(decide=decide, call="hold"))], INTRO)
    line = listed(body)[0]

    assert "@someone" not in line and "@\u200bsomeone" in line
    assert not any(c in line for c in "`<>[]|")
    assert len(line) < 220
    assert body.count(waiting_on_you.END) == 1
    assert "@someone" not in comment


def test_the_command_writes_the_body_and_the_comment(tmp_path: Path) -> None:
    (tmp_path / "prs.json").write_text(json.dumps([pr(12, box(call="hold"))]))
    (tmp_path / "body.md").write_text(INTRO)
    done = subprocess.run(
        [
            sys.executable,
            str(SCRIPTS / "waiting-on-you"),
            "--prs",
            str(tmp_path / "prs.json"),
            "--issue-body",
            str(tmp_path / "body.md"),
            "--now",
            "2026-12-10T14:17:00Z",
            "--body-out",
            str(tmp_path / "new.md"),
            "--comment-out",
            str(tmp_path / "mention.md"),
        ],
        capture_output=True,
        text=True,
    )

    assert done.returncode == 0, done.stderr
    assert listed((tmp_path / "new.md").read_text())[0].startswith("- #12 — Should the spool")
    assert (tmp_path / "mention.md").read_text().startswith("@thewisepup")
