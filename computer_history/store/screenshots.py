from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import NamedTuple

from computer_history.store.timefmt import to_utc, utc_iso

SCREENSHOT_STATUS_INDEX = "observations_screenshot_status"
# These expressions match the screenshot status index's columns exactly.
_FROM = "FROM observations WHERE source = 'screenshot'"
_STATUS = "json_extract(payload, '$.status')"
_IMAGE_BYTES = "json_extract(payload, '$.image_bytes')"
_TOTALS_SINCE = f"""
WITH RECURSIVE statuses (status) AS (
  SELECT MIN({_STATUS}) {_FROM}
  UNION ALL
  SELECT (SELECT MIN({_STATUS}) {_FROM} AND {_STATUS} > statuses.status)
  FROM statuses WHERE status IS NOT NULL
)
SELECT statuses.status, COUNT(*), SUM({_IMAGE_BYTES})
FROM statuses CROSS JOIN observations
  ON source = 'screenshot' AND {_STATUS} IS statuses.status AND started_at >= ?
GROUP BY 1
"""


class StatusTotal(NamedTuple):
    records: int
    image_bytes: int


class NewestScreenshot(NamedTuple):
    at: datetime
    app_name: str | None
    image_path: str | None


def screenshot_totals(
    conn: sqlite3.Connection, *, since: datetime | None = None
) -> dict[str, StatusTotal]:
    """Screenshot records and their summed image bytes by status, from a time on if given."""
    if since is None:
        rows = conn.execute(
            f"SELECT {_STATUS}, COUNT(*), SUM({_IMAGE_BYTES}) {_FROM} GROUP BY {_STATUS}"
        )
    else:
        rows = conn.execute(_TOTALS_SINCE, (utc_iso(since),))
    return {status: StatusTotal(count, summed or 0) for status, count, summed in rows}


def newest_screenshot(conn: sqlite3.Connection, status: str) -> NewestScreenshot | None:
    newest = conn.execute(
        f"SELECT started_at, id {_FROM} AND {_STATUS} = ? ORDER BY started_at DESC LIMIT 1",
        (status,),
    ).fetchone()
    if newest is None:
        return None
    app, path = conn.execute(
        "SELECT json_extract(payload, '$.app_name'), json_extract(payload, '$.image_path')"
        " FROM observations WHERE id = ?",
        (newest[1],),
    ).fetchone()
    return NewestScreenshot(to_utc(newest[0]), app, path)


def first_screenshot_at(
    conn: sqlite3.Connection, status: str, *, after: datetime | None = None
) -> datetime | None:
    later, params = ("", ()) if after is None else (" AND started_at > ?", (utc_iso(after),))
    (first,) = conn.execute(
        f"SELECT MIN(started_at) {_FROM} AND {_STATUS} = ?{later}", (status, *params)
    ).fetchone()
    return None if first is None else to_utc(first)
