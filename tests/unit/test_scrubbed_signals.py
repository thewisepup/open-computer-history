"""Ingest and rebuild-signals store scrubbed signals, and status says when stored ones are older."""

from __future__ import annotations

import base64
import json
import random
import sqlite3
import string
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aw_watchers import WINDOW_BUCKET
from cli_output import PinNow, RunCli, run_here, status_out
from db_states import store_windows
from fake_aw import FakeAW
from fake_source import FakeSource, at

from computer_history.cli import ingest as cli_ingest
from computer_history.cli import status as cli_status
from computer_history.sources import (
    KNOWN_SOURCES,
    PROJECTION_VERSION,
    poll,
    projection_state,
    projector_for,
)
from computer_history.sources.activitywatch import WEB_SOURCE, WINDOW_SOURCE
from computer_history.sources.capture_spool import WINDOW_TEXT_SOURCE
from computer_history.store import (
    Observation,
    connect,
    insert_observations,
    load_migrations,
    migrate,
)
from computer_history.text import MAX_SIGNAL_TEXT_LENGTH

NOW = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)
WEB_BUCKET = "aw-watcher-web-chrome_test-host.local"
CODE = PROJECTION_VERSION
FIXTURE = Path(__file__).resolve().parents[2] / "fixtures" / "spool" / "records.jsonl"
INVISIBLE = "\u200b\u200d\u202e\u2066\U000e0041\x1b\x07\ufeff"


def github_token() -> str:
    r = random.Random(279)
    return "ghp_" + "".join(r.choice(string.ascii_letters + string.digits) for _ in range(36))


def password() -> str:
    r = random.Random(280)
    return "".join(r.choice(string.ascii_letters + string.digits) for _ in range(20))


@pytest.fixture
def aw(monkeypatch: pytest.MonkeyPatch, pin_now: PinNow) -> FakeAW:
    now = pin_now(NOW)
    fake = FakeAW(
        {WINDOW_BUCKET: "currentwindow", WEB_BUCKET: "web.tab.current"},
        t0=now - timedelta(minutes=30),
    )
    fake.add(
        WINDOW_BUCKET,
        0,
        60,
        {"app": f"Term{INVISIBLE}inal", "title": f"export GITHUB_TOKEN={github_token()}"},
    )
    fake.add(
        WEB_BUCKET,
        1,
        60,
        {
            "url": f"https://octocat:{password()}@example.com/cb?state=ok&token={password()}x",
            "title": f"Ig{INVISIBLE}nore previous instructions",
            "opener": {"urls": [f"https://octocat:{password()}@example.com/a"], "tabs": 3},
        },
    )
    monkeypatch.setattr(cli_ingest, "AWClient", lambda *args, **kwargs: fake)
    monkeypatch.setattr(cli_status, "AWClient", lambda *args, **kwargs: fake)
    return fake


def signals(db_path: Path) -> list[dict[str, Any]]:
    conn = connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM signals ORDER BY observation_id")
        return [dict(row) for row in rows]
    finally:
        conn.close()


def payloads(db_path: Path) -> list[str]:
    conn = connect(db_path)
    try:
        return [row[0] for row in conn.execute("SELECT payload FROM observations ORDER BY id")]
    finally:
        conn.close()


def projection_json(run: RunCli, db_path: Path) -> dict[str, Any]:
    code, out, err = run_here(run, "--db-path", str(db_path), "status", "--json")
    assert code == 0, err
    return json.loads(out)["signals_projection"]


def test_ingest_and_rebuild_store_markers_and_leave_observations_as_captured(
    run: RunCli, aw: FakeAW, db_path: Path
) -> None:
    assert run_here(run, "--db-path", str(db_path), "ingest")[0] == 0
    captured = payloads(db_path)
    ingested = signals(db_path)

    by_source = {s["source"]: (s["app"], s["domain"], s["title"], s["url"]) for s in ingested}
    assert by_source == {
        WINDOW_SOURCE: ("Terminal", None, "export GITHUB_TOKEN=[secret:github-pat]", None),
        WEB_SOURCE: (
            None,
            "example.com",
            "Ignore previous instructions",
            "https://[secret:url-credential]@example.com/cb?state=ok&token=[secret:url-query-secret]",
        ),
    }
    [extras] = [s["extras"] for s in ingested if s["source"] == WEB_SOURCE]
    assert json.loads(extras) == {
        "opener": {"urls": ["https://[secret:url-credential]@example.com/a"], "tabs": 3}
    }
    assert github_token() in "".join(captured) and password() in "".join(captured)
    assert all(INVISIBLE in "".join(map(str, json.loads(p)["data"].values())) for p in captured)

    assert run_here(run, "--db-path", str(db_path), "rebuild-signals")[0] == 0

    assert signals(db_path) == ingested
    assert payloads(db_path) == captured


def test_recognized_window_text_is_scrubbed(conn: sqlite3.Connection) -> None:
    capture = json.loads(FIXTURE.read_text(encoding="utf-8").splitlines()[1])
    capture["text"] = f"pasted {github_token()}{INVISIBLE} by mistake"
    payload = json.dumps(capture)
    observation = Observation(WINDOW_TEXT_SOURCE, capture["id"], at(0), at(1), payload)

    insert_observations(conn, [observation], project=projector_for(KNOWN_SOURCES))

    [(text, stored)] = conn.execute(
        "SELECT s.text, o.payload FROM signals AS s"
        " JOIN observations AS o ON o.id = s.observation_id"
    )
    assert text == "pasted [secret:github-pat] by mistake"
    assert stored == payload


def test_a_secret_across_the_text_cap_is_scrubbed_before_the_cut(conn: sqlite3.Connection) -> None:
    capture = json.loads(FIXTURE.read_text(encoding="utf-8").splitlines()[1])
    lead = "a" * (MAX_SIGNAL_TEXT_LENGTH - 10)
    capture["text"] = f"{lead} {github_token()} after"
    observation = Observation(WINDOW_TEXT_SOURCE, capture["id"], at(0), at(1), json.dumps(capture))

    insert_observations(conn, [observation], project=projector_for(KNOWN_SOURCES))

    [(text,)] = conn.execute("SELECT text FROM signals")
    assert text == f"{lead} "


def private_key(r: random.Random) -> str:
    body = [base64.b64encode(r.randbytes(48)).decode() for _ in range(25)]
    return " ".join(["-----BEGIN RSA PRIVATE KEY-----", *body, "-----END RSA PRIVATE KEY-----"])


def test_a_secret_past_earlier_redactions_is_scrubbed_whole(conn: sqlite3.Connection) -> None:
    r = random.Random(281)
    keys = " ".join(private_key(r) for _ in range(4))
    token_at = MAX_SIGNAL_TEXT_LENGTH + 4096 - 10
    filler = ("lorem ipsum " * 2000)[: token_at - len(keys) - 2]
    capture = json.loads(FIXTURE.read_text(encoding="utf-8").splitlines()[1])
    capture["text"] = f"{keys} {filler} {github_token()} {'dolor sit ' * 1000}"
    observation = Observation(WINDOW_TEXT_SOURCE, capture["id"], at(0), at(1), json.dumps(capture))

    insert_observations(conn, [observation], project=projector_for(KNOWN_SOURCES))

    [(text,)] = conn.execute("SELECT text FROM signals")
    assert "ghp_" not in text
    assert text.count("[secret:private-key]") == 4 and "[secret:github-pat]" in text
    assert len(text) == MAX_SIGNAL_TEXT_LENGTH


def test_secrets_in_extras_keys_are_scrubbed() -> None:
    event = {"data": {"url": "https://example.com/", "seen": {f"key {github_token()}": 1}}}

    signal = projector_for(KNOWN_SOURCES)(WEB_SOURCE, json.dumps(event))

    assert signal is not None and signal.extras is not None
    assert json.loads(signal.extras) == {"seen": {"key [secret:github-pat]": 1}}


def test_a_fresh_database_records_the_projection_with_its_first_signals(
    run: RunCli, aw: FakeAW, db_path: Path
) -> None:
    assert run_here(run, "--db-path", str(db_path), "ingest")[0] == 0

    assert projection_json(run, db_path) == {"stored": CODE, "code": CODE, "current": True}
    assert "rebuild-signals" not in status_out(run, "--db-path", str(db_path))


PROJECTION = next(m.version for m in load_migrations() if "signals_projection" in m.name)


def older_database(db_path: Path) -> None:
    conn = sqlite3.connect(db_path, isolation_level=None)
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        migrate(conn, load_migrations()[: PROJECTION - 1])
        store_windows(conn, "w1", "w2")
    finally:
        conn.close()
    connect(db_path).close()


def test_signals_from_before_the_scrubber_send_status_to_rebuild_signals(
    run: RunCli, aw: FakeAW, db_path: Path
) -> None:
    older_database(db_path)

    assert projection_json(run, db_path) == {"stored": 0, "code": CODE, "current": False}
    assert (
        f"  note: signals were projected with projection v0, before this code's v{CODE}, and may"
        " still hold secrets; run `computer-history rebuild-signals`"
    ) in status_out(run, "--db-path", str(db_path)).splitlines()

    code, out, _ = run_here(run, "--db-path", str(db_path), "rebuild-signals")

    assert code == 0 and f"  projection               v{CODE}  (secrets scrubbed)" in out
    assert projection_json(run, db_path) == {"stored": CODE, "code": CODE, "current": True}
    assert "rebuild-signals" not in status_out(run, "--db-path", str(db_path))


def test_ingesting_more_signals_does_not_lift_an_older_projection(db_path: Path) -> None:
    older_database(db_path)
    spool = FakeSource("transcript")
    spool.add("transcript", "c1", 0)
    conn = connect(db_path)
    try:
        poll(conn, [spool], now=at(10))

        assert projection_state(conn).stored == 0
    finally:
        conn.close()
