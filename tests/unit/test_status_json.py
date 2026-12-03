"""status --json: one JSON object on stdout with the text report's facts and its exit code."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aw_watchers import AFK_BUCKET, WINDOW_BUCKET
from cli_output import PinNow, RunCli, run_here
from db_states import SUPPORTED, newer_db, outdated_db
from fake_aw import FakeAW

from computer_history.cli import ingest as cli_ingest
from computer_history.cli import status as cli_status
from computer_history.sources.activitywatch import AFK_SOURCE, WINDOW_SOURCE
from computer_history.store import MIN_GAP_SECONDS, connect
from computer_history.watchdog import Check

NOW = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
SECTIONS = {
    "generated_at",
    "database",
    "activitywatch",
    "ingest",
    "watchdog_checks",
    "sources",
    "coverage_gaps",
    "capture_agent",
    "screenshots",
    "rows",
    "signals_projection",
    "classification",
    "backups",
    "stable_install",
    "launch_agents",
    "stable_watchdog",
}


@pytest.fixture
def aw(monkeypatch: pytest.MonkeyPatch, pin_now: PinNow) -> FakeAW:
    now = pin_now(NOW)
    fake = FakeAW(
        {WINDOW_BUCKET: "currentwindow", AFK_BUCKET: "afkstatus"}, t0=now - timedelta(minutes=60)
    )
    fake.add(WINDOW_BUCKET, 0, 600, {"app": "Code", "title": "cli.py"})
    fake.add(WINDOW_BUCKET, 40, 1170, {"app": "Chrome", "title": "Docs"})
    fake.add(AFK_BUCKET, 0, 1800, {"status": "not-afk"})
    fake.add(AFK_BUCKET, 30, 1770, {"status": "afk"})
    monkeypatch.setattr(cli_ingest, "AWClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli_status, "AWClient", lambda *args, **kwargs: fake)
    return fake


def status_json(run: RunCli, db_path: Path) -> tuple[int, dict[str, Any], str]:
    code, out, err = run_here(run, "--db-path", str(db_path), "status", "--json")
    return code, json.loads(out), err


def utc(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    assert parsed.utcoffset() == timedelta(0), value
    return parsed


def test_status_json_is_one_object_with_the_text_reports_facts(
    run: RunCli, aw: FakeAW, db_path: Path
) -> None:
    assert run_here(run, "--db-path", str(db_path), "ingest")[0] == 0
    _, text, _ = run_here(run, "--db-path", str(db_path), "status")

    code, doc, err = status_json(run, db_path)

    assert code == 0
    assert err.startswith("Profile ")
    assert set(doc) == SECTIONS
    assert doc["database"]["state"] == "ready"
    assert doc["database"]["schema_version"] == SUPPORTED
    assert doc["database"]["size_bytes"] == db_path.stat().st_size
    assert doc["activitywatch"]["reachable"] is True
    assert doc["activitywatch"]["sources"] == [AFK_SOURCE, WINDOW_SOURCE]
    checks = {found["check"]: found for found in doc["watchdog_checks"]}
    assert set(checks) == {check.name.lower() for check in Check}
    assert all(
        {"state", "reason", "last_seen", "detail"} <= set(found) for found in checks.values()
    )
    for source in doc["sources"]:
        count = f"{source['observations']:,} observations"
        assert re.search(rf"{source['source']}\s+{count}", text)
        utc(source["settled_until"])
    for table, n in doc["rows"].items():
        assert re.search(rf"\n  {table}\s+{n:,}\n", text)
    gaps = {checked["source"]: checked["gaps"] for checked in doc["coverage_gaps"]["sources"]}
    [gap] = gaps[WINDOW_SOURCE]
    assert gap["state"] == "unobserved"
    assert gap["seconds"] == 1800 >= MIN_GAP_SECONDS
    assert utc(gap["end"]) - utc(gap["start"]) == timedelta(minutes=30)
    assert gaps[AFK_SOURCE] == []
    assert doc["capture_agent"]["reported"] is False
    assert doc["screenshots"]["reported"] is False


def test_status_json_says_a_missing_database_is_not_created_yet(
    run: RunCli, aw: FakeAW, tmp_path: Path
) -> None:
    missing = tmp_path / "nowhere" / "history.db"

    code, doc, _ = status_json(run, missing)

    assert code == 0
    assert set(doc) == SECTIONS
    assert doc["database"] == {
        "path": str(missing),
        "state": "missing",
        "created": False,
        "size_bytes": None,
        "wal_bytes": None,
        "schema_version": None,
        "supported_schema_version": SUPPORTED,
        "error": None,
    }
    assert doc["sources"] is None and doc["rows"] is None
    assert not missing.parent.exists()


@pytest.mark.parametrize(
    ("make", "state", "code"),
    [
        (outdated_db, "outdated", 0),
        (newer_db, "newer", 1),
        (lambda path: path.write_bytes(b"not a database" * 100), "unreadable", 1),
    ],
    ids=["outdated", "newer", "not a database"],
)
def test_status_json_exits_as_the_text_report_does(
    run: RunCli, aw: FakeAW, db_path: Path, make: Any, state: str, code: int
) -> None:
    make(db_path)
    text_code, _, text_err = run_here(run, "--db-path", str(db_path), "status")

    json_code, doc, err = status_json(run, db_path)

    assert json_code == text_code == code
    assert doc["database"]["state"] == state
    assert err.partition("\n")[2] == text_err


def test_status_json_on_a_fresh_database_has_empty_sections(
    run: RunCli, aw: FakeAW, db_path: Path
) -> None:
    connect(db_path).close()

    code, doc, _ = status_json(run, db_path)

    assert code == 0
    assert doc["sources"] == []
    assert doc["coverage_gaps"]["sources"] == []
    assert doc["rows"]["observations"] == 0
