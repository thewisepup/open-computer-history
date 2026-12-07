"""Stored history for classification tests: AFK verdicts, focused windows, tabs and captured
text at minutes after a start, projected as ingest projects them, stored at a chosen instant, and
settled up to a minute."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from itertools import count

from projectors import AW
from spool_records import spool_line

from computer_history.classify import API_KEY_ACCOUNT, API_KEY_SERVICES, window_key
from computer_history.sources import PROJECTION_VERSION
from computer_history.sources.activitywatch import AFK_SOURCE, WEB_SOURCE, WINDOW_SOURCE
from computer_history.sources.capture_spool import (
    KEPT_STATUS,
    SCREENSHOT_SOURCE,
    WINDOW_TEXT_SOURCE,
    RecordKind,
)
from computer_history.store import (
    Observation,
    Profile,
    ProgressUpdate,
    insert_observations,
    utc_iso,
)
from computer_history.store.classification import ProjectStatus, WindowOutcome, ledger_rows

ZONE = "America/Los_Angeles"
NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
KEYED_HOST = {
    (API_KEY_SERVICES[Profile.DEV], API_KEY_ACCOUNT): "sk-or-v1-" + "0123456789abcdef" * 4
}
PROJECT = "Computer History"
OTHER = "Wedding"


class History:
    def __init__(self, conn: sqlite3.Connection, start: datetime) -> None:
        self.conn = conn
        self.start = start
        self.ingested: datetime | None = None
        self._ids = count(1)

    def at(self, minute: float) -> datetime:
        return self.start + timedelta(minutes=minute)

    def key(self, minute: float) -> str:
        """The name the model sees for the classification window starting at the minute."""
        return window_key(self.at(minute))

    def afk(self, start: float, end: float, *, afk: bool = False) -> None:
        self._event(AFK_SOURCE, start, end, {"status": "afk" if afk else "not-afk"})

    def focus(self, start: float, end: float, app: str = "Cursor", title: str = "main.py") -> None:
        self._event(WINDOW_SOURCE, start, end, {"app": app, "title": title})

    def tab(self, start: float, end: float, url: str, title: str = "a page") -> None:
        self._event(WEB_SOURCE, start, end, {"url": url, "title": title})

    def active(self, start: float, end: float, app: str = "Cursor", title: str = "main.py") -> None:
        """Not AFK and focused on the app for the span."""
        self.afk(start, end)
        self.focus(start, end, app, title)

    def window_text(
        self, minute: float, text: str = "t", app: str = "Cursor", title: str = "main.py"
    ) -> None:
        """Text the capture agent read from the app's window at the minute."""
        self._capture(WINDOW_TEXT_SOURCE, minute, app_name=app, window_title=title, text=text)

    def recognized_text(
        self, minute: float, text: str, app: str = "Cursor", title: str = "main.py"
    ) -> None:
        """Text recognized in a screenshot of the app's window taken at the minute."""
        self._capture(
            SCREENSHOT_SOURCE,
            minute,
            RecordKind.SCREENSHOT,
            app_name=app,
            window_title=title,
            text=text,
            status=KEPT_STATUS,
            capture_id=f"00000000-0000-4000-9000-{next(self._ids):012x}",
            image_path="screenshots/shot.jpg",
            image_bytes=1,
            perceptual_hash="0" * 16,
            text_sha256="0" * 64,
            full_text_bytes=len(text.encode()),
            text_cut_off=False,
            trigger=None,
            timed_out=None,
        )

    def moment(self, minute: float, kind: RecordKind) -> None:
        """A slept or woke record the capture agent wrote at the minute."""
        self._capture(WINDOW_TEXT_SOURCE, minute, kind)

    def settle(self, minute: float, *streams: str) -> None:
        """The streams, every ActivityWatch stream by default, settled up to the minute."""
        until = self.at(minute)
        for stream in streams or (WINDOW_SOURCE, AFK_SOURCE, WEB_SOURCE):
            insert_observations(
                self.conn,
                [],
                project=AW,
                progress=ProgressUpdate(stream, utc_iso(until), until),
                now=self.ingested,
            )

    def _event(self, stream: str, start: float, end: float, data: dict[str, object]) -> None:
        event_id = next(self._ids)
        began = self.at(start)
        payload = {
            "id": event_id,
            "timestamp": began.isoformat(),
            "duration": (end - start) * 60,
            "data": data,
        }
        insert_observations(
            self.conn,
            [Observation(stream, str(event_id), began, self.at(end), json.dumps(payload))],
            project=AW,
            projection=PROJECTION_VERSION,
            now=self.ingested,
        )

    def _capture(
        self,
        stream: str,
        minute: float,
        kind: RecordKind = RecordKind.CAPTURE,
        **fields: object,
    ) -> None:
        when, record_id = self.at(minute), next(self._ids)
        line = spool_line(record_id, when, kind, **fields)
        insert_observations(
            self.conn,
            [Observation(stream, str(record_id), when, when, line)],
            project=AW,
            projection=PROJECTION_VERSION,
            now=self.ingested,
        )


def add_project(conn: sqlite3.Connection, name: str) -> int:
    cursor = conn.execute(
        "INSERT INTO projects (name, match_key, status, created_at)"
        " VALUES (?, ?, ?, '2026-11-01T00:00:00.000000Z')",
        (name, name.lower(), ProjectStatus.CONFIRMED.value),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def outcomes(conn: sqlite3.Connection, history: History) -> dict[float, WindowOutcome]:
    """Each ledger row's outcome by its window's minute after the history's start."""
    rows = ledger_rows(conn, history.at(-60), history.at(24 * 60))
    return {(row.start - history.start).total_seconds() / 60: row.outcome for row in rows}
