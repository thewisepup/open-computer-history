"""What the store reports for a dataset, in the manifest's terms, read through the real store."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from shared_datasets import SharedDataset

from computer_history.sources.activitywatch import (
    AFK_SOURCE,
    WEB_SOURCE,
    WINDOW_SOURCE,
    stored_afk_spans,
    stored_app_spans,
)
from computer_history.sources.capture_spool import (
    WINDOW_TEXT_SOURCE,
    capture_coverage,
    stored_records,
)
from computer_history.store import Gap, connect, connect_immutable, find_gaps, payload_values
from computer_history.store.classification import (
    CLASSIFICATION_WINDOW,
    WindowOutcome,
    blocks_between,
    ledger_rows,
)
from computer_history.synthetic import DATABASE_NAME, MANIFEST_NAME, Dataset, Manifest, Totals
from computer_history.synthetic.activitywatch import HOST
from computer_history.synthetic.expected_classification import ExpectedBlock
from computer_history.synthetic.spool import RENDERED_SPOOL_FOLDER
from computer_history.text import extract_domain, match_key

DATASET_FILES = sorted([DATABASE_NAME, MANIFEST_NAME, RENDERED_SPOOL_FOLDER])


def stored_totals(conn: sqlite3.Connection, lo: datetime, hi: datetime) -> Totals:
    """Foreground, attended and AFK time the store reports between lo and hi."""
    apps = [(s.start, s.end, s.app) for s in stored_app_spans(conn, lo, hi, hostname=HOST)]
    afk = stored_afk_spans(conn, lo, hi)
    web = payload_values(conn, WEB_SOURCE, lo, hi, ("$.data.url",))
    domains = [(row.started_at, row.ended_at, extract_domain(row.values[0])) for row in web]
    present = [(span.start, span.end) for span in afk if not span.afk]
    attended = [
        (max(start, p_start), min(end, p_end), app)
        for start, end, app in apps
        for p_start, p_end in present
    ]
    away = [(span.start, span.end, "afk") for span in afk if span.afk]
    return Totals(
        foreground_app_seconds=_seconds_by_key(apps, lo, hi),
        foreground_domain_seconds=_seconds_by_key(domains, lo, hi),
        attended_app_seconds=_seconds_by_key(attended, lo, hi),
        afk_seconds=_seconds_by_key(away, lo, hi).get("afk", 0.0),
    )


def stored_days(conn: sqlite3.Connection, manifest: Manifest) -> dict[str, Totals]:
    return {
        day: stored_totals(conn, lo, hi)
        for day, (lo, hi) in local_days(manifest.start, manifest.end, manifest.timezone)
    }


def local_days(
    start: datetime, end: datetime, timezone: str
) -> Iterator[tuple[str, tuple[datetime, datetime]]]:
    """Each local day from start to end, with the UTC times it begins and ends."""
    zone = ZoneInfo(timezone)
    day = start.astimezone(zone).date()
    while (lo := datetime.combine(day, time(), zone).astimezone(UTC)) < end:
        day += timedelta(days=1)
        yield (day - timedelta(days=1)).isoformat(), (lo, datetime.combine(day, time(), zone))


def _seconds_by_key(
    spans: Sequence[tuple[datetime, datetime, str | None]], lo: datetime, hi: datetime
) -> dict[str, float]:
    found: Counter[str] = Counter()
    for start, end, key in spans:
        overlap = min(end, hi) - max(start, lo)
        if key is not None and overlap > timedelta(0):
            found[key] += overlap // timedelta(milliseconds=1)
    return {key: ms / 1000 for key, ms in sorted(found.items())}


def stored_gaps(dataset: Dataset | SharedDataset) -> tuple[dict[str, tuple[Gap, ...]], list, list]:
    """Each source's unobserved gaps over the range, plus the capture records and AFK spans read."""
    start, end = dataset.timeline.start, dataset.timeline.end
    shared = isinstance(dataset, SharedDataset)
    conn = connect_immutable(dataset.db_path) if shared else connect(dataset.db_path)
    try:
        gaps = {
            source: tuple(find_gaps(conn, source, start, end, min_gap_seconds=1))
            for source in (WINDOW_SOURCE, AFK_SOURCE)
        }
        records = stored_records(conn, start, end)
        afk = stored_afk_spans(conn, start, end)
    finally:
        conn.close()
    coverage = capture_coverage(
        records,
        active=[(s.start, s.end) for s in afk if not s.afk],
        known=[(s.start, s.end) for s in afk],
        start=start,
        end=end,
        before=None,
        min_gap_seconds=1,
    )
    return {**gaps, WINDOW_TEXT_SOURCE: coverage.unobserved}, records, afk


def expected_outcomes(manifest: Manifest) -> dict[datetime, WindowOutcome]:
    """Each classification window's outcome as the manifest records it."""
    found: dict[datetime, WindowOutcome] = {}
    for span in manifest.classification.outcomes:
        at = span.start
        while at < span.end:
            found[at] = span.outcome
            at += CLASSIFICATION_WINDOW
    return found


def stored_outcomes(conn: sqlite3.Connection, manifest: Manifest) -> dict[datetime, WindowOutcome]:
    """Each classification window's outcome as the ledger holds it."""
    rows = ledger_rows(conn, manifest.start - timedelta(days=1), manifest.end + timedelta(days=1))
    return {row.start: row.outcome for row in rows}


def stored_blocks(conn: sqlite3.Connection, manifest: Manifest) -> list[ExpectedBlock]:
    """The blocks the store holds, in the manifest's terms: projects by match key."""
    return [
        ExpectedBlock(
            block.started_at,
            block.ended_at,
            None if block.project is None else match_key(block.project),
            block.work_type,
            round(block.confidence or 0.0, 6),
            block.summary or "",
            block.tags,
        )
        for block in blocks_between(conn, manifest.start, manifest.end + timedelta(days=1))
    ]


def expected_blocks(manifest: Manifest) -> list[ExpectedBlock]:
    return [
        replace(block, confidence=round(block.confidence, 6))
        for block in manifest.classification.blocks
    ]
