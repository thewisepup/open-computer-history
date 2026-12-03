"""The classified frontier: one ledger row per decided classification window, and one
classification_runs row per run."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum

from computer_history.store.timefmt import to_utc, utc_iso

CLASSIFICATION_WINDOW = timedelta(minutes=5)
MAX_WINDOW_ATTEMPTS = 3


def grid_floor(at: datetime) -> datetime:
    """The start of the classification window holding the instant."""
    at = at.astimezone(UTC)
    return at.replace(minute=at.minute - at.minute % 5, second=0, microsecond=0)


class WindowOutcome(Enum):
    LABELLED = "labelled"
    AFK = "afk"
    EMPTY = "empty"
    UNOBSERVED = "unobserved"
    FAILED = "failed"
    CAPPED = "capped"


class RunStatus(Enum):
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CAPPED = "capped"


class RunKind(Enum):
    """What a run did: classify windows, or ask for work-type suggestions, the one kind of run
    that sends no digest and so has no digest version."""

    CLASSIFY = "classify"
    SUGGEST = "suggest"


_RUNS_OF_KIND = {
    RunKind.CLASSIFY: "digest_version IS NOT NULL",
    RunKind.SUGGEST: "digest_version IS NULL",
}


class CapLimit(Enum):
    """The spend cap limit a capped run stopped at, kept in its error column."""

    DAILY = "daily"
    MONTHLY = "monthly"


@dataclass(frozen=True)
class WindowLabel:
    """The validated answer for one classification window, with project and work type as ids."""

    project_id: int | None
    work_type_id: int | None
    confidence: float
    summary: str
    tags: tuple[str, ...]


@dataclass(frozen=True)
class DecidedWindow:
    """A classification window's outcome, with its label when it was labelled and its missing
    streams."""

    start: datetime
    outcome: WindowOutcome
    label: WindowLabel | None = None
    missing_streams: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (self.label is None) == (self.outcome is WindowOutcome.LABELLED):
            raise ValueError(f"only a labelled window carries a label: {self.outcome.value}")


@dataclass(frozen=True)
class RunTotals:
    windows: Mapping[WindowOutcome, int]
    input_tokens: int
    output_tokens: int
    cost: float


_COUNT_COLUMNS = {outcome: f"{outcome.value}_windows" for outcome in WindowOutcome}
_TOTAL_COLUMNS = (*_COUNT_COLUMNS.values(), "input_tokens", "output_tokens", "cost")
_TOTALS = ", ".join(f"{column} = ?" for column in _TOTAL_COLUMNS)

_INSERT_WINDOW = """
INSERT INTO classification_windows
  (window_start, run_id, outcome, missing_sources, attempts, project_id, work_type_id, confidence,
   summary, tags)
VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?, ?)
ON CONFLICT (window_start) DO UPDATE SET
  run_id = excluded.run_id,
  outcome = excluded.outcome,
  missing_sources = excluded.missing_sources,
  attempts = classification_windows.attempts + 1,
  project_id = excluded.project_id,
  work_type_id = excluded.work_type_id,
  confidence = excluded.confidence,
  summary = excluded.summary,
  tags = excluded.tags
WHERE classification_windows.outcome = 'failed'
"""


def start_run(
    conn: sqlite3.Connection,
    *,
    started_at: datetime,
    range_start: datetime,
    range_end: datetime,
    model: str,
    digest_version: int | None,
    text_budget: int | None = None,
) -> int:
    """Record a run as running and return its id; a suggestion run has no digest version."""
    cursor = conn.execute(
        "INSERT INTO classification_runs"
        " (started_at, range_start, range_end, model, digest_version, text_budget, status)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            utc_iso(started_at),
            utc_iso(range_start),
            utc_iso(range_end),
            model,
            digest_version,
            text_budget,
            RunStatus.RUNNING.value,
        ),
    )
    run_id = cursor.lastrowid
    if run_id is None:
        raise RuntimeError("classification_runs insert returned no id")
    return run_id


def record_run_totals(conn: sqlite3.Connection, run_id: int, totals: RunTotals) -> None:
    """Save what a run has decided and spent so far, so its spend counts even if it never
    finishes."""
    conn.execute(
        f"UPDATE classification_runs SET {_TOTALS} WHERE id = ?", (*_totals(totals), run_id)
    )


def finish_run(
    conn: sqlite3.Connection,
    run_id: int,
    *,
    finished_at: datetime,
    status: RunStatus,
    totals: RunTotals,
    error: str | None = None,
) -> None:
    conn.execute(
        f"UPDATE classification_runs SET finished_at = ?, status = ?, error = ?, {_TOTALS}"
        " WHERE id = ?",
        (utc_iso(finished_at), status.value, error, *_totals(totals), run_id),
    )


def capped_runs_since(conn: sqlite3.Connection, since: datetime, limit: CapLimit) -> int:
    """How many runs started at or after the instant stopped at the limit."""
    return conn.execute(
        "SELECT COUNT(*) FROM classification_runs"
        " WHERE started_at >= ? AND status = ? AND error = ?",
        (utc_iso(since), RunStatus.CAPPED.value, limit.value),
    ).fetchone()[0]


def run_cost_since(conn: sqlite3.Connection, since: datetime) -> float:
    """What the runs started at or after the instant have spent, in US dollars."""
    return conn.execute(
        "SELECT COALESCE(SUM(cost), 0) FROM classification_runs WHERE started_at >= ?",
        (utc_iso(since),),
    ).fetchone()[0]


@dataclass(frozen=True)
class SentWindowMeans:
    """The mean cost and tokens of one window sent to the model."""

    cost: float
    input_tokens: float
    output_tokens: float


def sent_window_means(conn: sqlite3.Connection, since: datetime | None) -> SentWindowMeans | None:
    """The mean cost and tokens of a window sent to the model by runs started at or after the
    instant, or by every run, or None when they sent none."""
    cost, input_tokens, output_tokens, sent = conn.execute(
        "SELECT COALESCE(SUM(cost), 0), COALESCE(SUM(input_tokens), 0),"
        " COALESCE(SUM(output_tokens), 0), COALESCE(SUM(labelled_windows + failed_windows), 0)"
        f" FROM classification_runs WHERE {_RUNS_OF_KIND[RunKind.CLASSIFY]}"
        " AND (? IS NULL OR started_at >= ?)",
        (None, None) if since is None else (utc_iso(since),) * 2,
    ).fetchone()
    if not sent:
        return None
    return SentWindowMeans(cost / sent, input_tokens / sent, output_tokens / sent)


@dataclass(frozen=True)
class SentWindows:
    """How many windows starting at or after an instant were sent to the model, and the earliest
    one's start."""

    count: int
    earliest: datetime | None


def sent_windows_since(conn: sqlite3.Connection, since: datetime) -> SentWindows:
    """The windows starting at or after the instant that were sent to the model: labelled or
    failed."""
    count, earliest = conn.execute(
        "SELECT COUNT(*), MIN(window_start) FROM classification_windows"
        " WHERE window_start >= ? AND outcome IN (?, ?)",
        (utc_iso(since), WindowOutcome.LABELLED.value, WindowOutcome.FAILED.value),
    ).fetchone()
    return SentWindows(count, None if earliest is None else to_utc(earliest))


def cost_per_token(conn: sqlite3.Connection, since: datetime | None) -> float | None:
    """The mean cost of a token sent or received by runs started at or after the instant, or by
    every run, or None when they used none."""
    cost, tokens = conn.execute(
        "SELECT COALESCE(SUM(cost), 0), COALESCE(SUM(input_tokens + output_tokens), 0)"
        " FROM classification_runs WHERE ? IS NULL OR started_at >= ?",
        (None, None) if since is None else (utc_iso(since),) * 2,
    ).fetchone()
    return cost / tokens if tokens else None


def reopen_capped_windows(conn: sqlite3.Connection) -> int:
    """Delete every capped window's ledger row, so it is still to do again, and return how
    many."""
    return conn.execute(
        "DELETE FROM classification_windows WHERE outcome = ?", (WindowOutcome.CAPPED.value,)
    ).rowcount


def failed_window_count(conn: sqlite3.Connection) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM classification_windows WHERE outcome = ?",
        (WindowOutcome.FAILED.value,),
    ).fetchone()[0]


def reopen_failed_windows(conn: sqlite3.Connection) -> int:
    """Delete every failed window's ledger row, attempts left or not, so it is still to do again,
    and return how many."""
    return conn.execute(
        "DELETE FROM classification_windows WHERE outcome = ?", (WindowOutcome.FAILED.value,)
    ).rowcount


def _totals(totals: RunTotals) -> tuple[int | float, ...]:
    counts = (totals.windows.get(outcome, 0) for outcome in _COUNT_COLUMNS)
    return (*counts, totals.input_tokens, totals.output_tokens, totals.cost)


def decided_window_starts(
    conn: sqlite3.Connection, start: datetime, end: datetime
) -> set[datetime]:
    """The starts of the classification windows in the span whose ledger row needs no more work:
    every row but a failed one with attempts left."""
    rows = conn.execute(
        "SELECT window_start FROM classification_windows"
        " WHERE window_start >= ? AND window_start < ?"
        " AND NOT (outcome = ? AND attempts < ?)",
        (utc_iso(start), utc_iso(end), WindowOutcome.FAILED.value, MAX_WINDOW_ATTEMPTS),
    )
    return {to_utc(row[0]) for row in rows}


def windows_to_do(conn: sqlite3.Connection, start: datetime, end: datetime) -> int:
    """How many windows in the span have no ledger row, a capped one or a retryable failed one."""
    [done] = conn.execute(
        "SELECT COUNT(*) FROM classification_windows"
        " WHERE window_start >= ? AND window_start < ? AND outcome != ?"
        " AND NOT (outcome = ? AND attempts < ?)",
        (
            utc_iso(start),
            utc_iso(end),
            WindowOutcome.CAPPED.value,
            WindowOutcome.FAILED.value,
            MAX_WINDOW_ATTEMPTS,
        ),
    ).fetchone()
    return max(0, (end - start) // CLASSIFICATION_WINDOW - done)


def labelled_time_since(conn: sqlite3.Connection, since: datetime) -> timedelta:
    """How much time the labelled classification windows starting at or after since cover."""
    [count] = conn.execute(
        "SELECT COUNT(*) FROM classification_windows WHERE outcome = ? AND window_start >= ?",
        (WindowOutcome.LABELLED.value, utc_iso(since)),
    ).fetchone()
    return CLASSIFICATION_WINDOW * count


def insert_windows(
    conn: sqlite3.Connection, run_id: int, windows: Iterable[DecidedWindow]
) -> list[DecidedWindow]:
    """Write each window's ledger row unless a row other than a failed one is already there,
    returning the windows written."""
    written: list[DecidedWindow] = []
    for window in windows:
        label = window.label
        cursor = conn.execute(
            _INSERT_WINDOW,
            (
                utc_iso(window.start),
                run_id,
                window.outcome.value,
                _missing_text(window.missing_streams),
                *(
                    (None,) * 5
                    if label is None
                    else (
                        label.project_id,
                        label.work_type_id,
                        label.confidence,
                        label.summary,
                        json.dumps(list(label.tags)),
                    )
                ),
            ),
        )
        if cursor.rowcount:
            written.append(window)
    return written


def _missing_text(streams: tuple[str, ...]) -> str | None:
    return json.dumps(sorted(streams)) if streams else None


_LATE_WINDOWS = f"""
SELECT w.window_start FROM classification_windows AS w
JOIN classification_runs AS r ON r.id = w.run_id
WHERE w.window_start >= ? AND w.window_start < ? AND w.missing_sources IS NOT NULL
AND EXISTS (
  SELECT 1 FROM json_each(w.missing_sources) AS m
  JOIN observations AS o ON o.source = m.value
  WHERE o.started_at >= COALESCE((
      SELECT strftime('%Y-%m-%dT%H:%M:%S', w.window_start, '-' || l.longest_seconds || ' seconds')
      FROM observation_lengths AS l WHERE l.source = m.value), '')
    AND o.started_at < strftime('%Y-%m-%dT%H:%M:%S', w.window_start,
      '+{int(CLASSIFICATION_WINDOW.total_seconds())} seconds') || '.000000Z'
    AND (o.ended_at > w.window_start OR o.started_at = w.window_start)
    AND o.ingested_at > r.started_at)
AND w.attempts < {MAX_WINDOW_ATTEMPTS}
ORDER BY w.window_start
"""


def late_windows(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[datetime]:
    """The windows in the span that late data has reached and with attempts left, oldest
    first."""
    rows = conn.execute(_LATE_WINDOWS, (utc_iso(start), utc_iso(end)))
    return [to_utc(row[0]) for row in rows]


def add_attempts(conn: sqlite3.Connection, starts: Iterable[datetime]) -> None:
    """Count one more attempt on each window's row, keeping its outcome and label."""
    conn.executemany(
        "UPDATE classification_windows SET attempts = attempts + 1"
        " WHERE window_start = ? AND outcome != ?",
        ((utc_iso(start), WindowOutcome.FAILED.value) for start in starts),
    )


def delete_windows(conn: sqlite3.Connection, starts: Iterable[datetime]) -> None:
    conn.executemany(
        "DELETE FROM classification_windows WHERE window_start = ?",
        ((utc_iso(start),) for start in starts),
    )


@dataclass(frozen=True)
class FailedWindows:
    """How many classification windows failed with no attempts left, and the oldest one's start."""

    count: int
    oldest: datetime


def failed_windows(conn: sqlite3.Connection) -> FailedWindows | None:
    """The failed classification windows no run tries again, or None when there are none."""
    count, oldest = conn.execute(
        "SELECT COUNT(*), MIN(window_start) FROM classification_windows"
        " WHERE outcome = ? AND attempts >= ?",
        (WindowOutcome.FAILED.value, MAX_WINDOW_ATTEMPTS),
    ).fetchone()
    return FailedWindows(count, to_utc(oldest)) if count else None


@dataclass(frozen=True)
class LedgerRow:
    start: datetime
    outcome: WindowOutcome
    label: WindowLabel | None


def ledger_rows(
    conn: sqlite3.Connection, start: datetime, end: datetime, *, decided_after: int | None = None
) -> list[LedgerRow]:
    """The ledger rows of the classification windows starting in the span, oldest first, only
    those a run after the given one decided when one is given."""
    rows = conn.execute(
        "SELECT window_start, outcome, project_id, work_type_id, confidence, summary, tags"
        " FROM classification_windows WHERE window_start >= ? AND window_start < ?"
        " AND (? IS NULL OR run_id > ?) ORDER BY window_start",
        (utc_iso(start), utc_iso(end), decided_after, decided_after),
    )
    return [_ledger_row(*row) for row in rows]


def _ledger_row(
    start: str,
    outcome: str,
    project_id: int | None,
    work_type_id: int | None,
    confidence: float | None,
    summary: str | None,
    tags: str | None,
) -> LedgerRow:
    decided = WindowOutcome(outcome)
    label = None
    if decided is WindowOutcome.LABELLED:
        label = WindowLabel(
            project_id,
            work_type_id,
            confidence or 0.0,
            summary or "",
            tuple(json.loads(tags)) if tags else (),
        )
    return LedgerRow(to_utc(start), decided, label)


@dataclass(frozen=True)
class WindowRecord:
    """A classification window's whole ledger row, with its label's project and work type
    named."""

    start: datetime
    run_id: int
    outcome: WindowOutcome
    attempts: int
    missing_streams: tuple[str, ...]
    label: WindowLabel | None
    project: str | None
    work_type: str | None


def window_record(conn: sqlite3.Connection, start: datetime) -> WindowRecord | None:
    """The ledger row of the classification window starting at the instant, or None."""
    row = conn.execute(
        "SELECT w.window_start, w.outcome, w.project_id, w.work_type_id, w.confidence,"
        " w.summary, w.tags, w.run_id, w.attempts, w.missing_sources, p.name, t.name"
        " FROM classification_windows AS w"
        " LEFT JOIN projects AS p ON p.id = w.project_id"
        " LEFT JOIN work_types AS t ON t.id = w.work_type_id"
        " WHERE w.window_start = ?",
        (utc_iso(start),),
    ).fetchone()
    if row is None:
        return None
    ledger = _ledger_row(*row[:7])
    run_id, attempts, missing, project, work_type = row[7:]
    return WindowRecord(
        ledger.start,
        run_id,
        ledger.outcome,
        attempts,
        tuple(json.loads(missing)) if missing else (),
        ledger.label,
        project,
        work_type,
    )


@dataclass(frozen=True)
class RunRecord:
    """A classification run as recorded: when and over what span it ran, with which model and
    digest version, how it ended, and its totals."""

    id: int
    started_at: datetime
    finished_at: datetime | None
    range_start: datetime
    range_end: datetime
    model: str
    digest_version: int | None
    status: RunStatus
    error: str | None
    totals: RunTotals

    @property
    def kind(self) -> RunKind:
        return RunKind.CLASSIFY if self.digest_version is not None else RunKind.SUGGEST


_RUN_COLUMNS = (
    "id, started_at, finished_at, range_start, range_end, model, digest_version, status, error,"
    f" json_array({', '.join(_COUNT_COLUMNS.values())}), input_tokens, output_tokens, cost"
)


def run_record(conn: sqlite3.Connection, run_id: int) -> RunRecord | None:
    row = conn.execute(
        f"SELECT {_RUN_COLUMNS} FROM classification_runs WHERE id = ?", (run_id,)
    ).fetchone()
    return None if row is None else _run_record(*row)


def recent_runs(
    conn: sqlite3.Connection, limit: int, kind: RunKind | None = None
) -> list[RunRecord]:
    """The most recent runs, of the kind when one is given, newest first."""
    where = "" if kind is None else f"WHERE {_RUNS_OF_KIND[kind]}"
    rows = conn.execute(
        f"SELECT {_RUN_COLUMNS} FROM classification_runs {where} ORDER BY id DESC LIMIT ?",
        (limit,),
    )
    return [_run_record(*row) for row in rows]


def _run_record(
    run_id: int,
    started_at: str,
    finished_at: str | None,
    range_start: str,
    range_end: str,
    model: str,
    digest_version: int | None,
    status: str,
    error: str | None,
    counts: str,
    input_tokens: int,
    output_tokens: int,
    cost: float,
) -> RunRecord:
    return RunRecord(
        run_id,
        to_utc(started_at),
        None if finished_at is None else to_utc(finished_at),
        to_utc(range_start),
        to_utc(range_end),
        model,
        digest_version,
        RunStatus(status),
        error,
        RunTotals(
            dict(zip(_COUNT_COLUMNS, json.loads(counts), strict=True)),
            input_tokens,
            output_tokens,
            cost,
        ),
    )
