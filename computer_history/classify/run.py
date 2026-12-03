from __future__ import annotations

import logging
import sqlite3
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from computer_history.classify.audit import CALL_RETENTION, stored_prompt
from computer_history.classify.client import (
    MODEL,
    ModelCallFailed,
    ModelClient,
    ModelTimeout,
    Usage,
)
from computer_history.classify.digest import DIGEST_VERSION, window_key
from computer_history.classify.labels import InvalidReply, ParsedLabel, Rejection, parse_labels
from computer_history.classify.prompt import build_request
from computer_history.classify.windows import (
    WindowActivity,
    observe_windows,
    pending_windows,
    settled_range,
)
from computer_history.failures import CommandFailed
from computer_history.logs import Fields, fields, unit
from computer_history.sources import projection_state
from computer_history.store import (
    CLASSIFICATION_WINDOW,
    ActiveWorkType,
    ClassificationCall,
    DecidedWindow,
    ListedProject,
    RunStatus,
    RunTotals,
    WindowLabel,
    WindowOutcome,
    active_work_types,
    finish_run,
    insert_call,
    listed_projects,
    prune_calls,
    record_windows,
    start_run,
)

MAX_BATCH_WINDOWS = 6
BATCH_ATTEMPTS = 2
MAX_BATCH_GAP = timedelta(minutes=30)

log = logging.getLogger(__name__)


class SignalsOutdated(CommandFailed):
    """Stored signals were projected before this code's projection version, so they may still
    hold secrets."""


class ClassifyFailed(CommandFailed):
    """A model call brought back no reply for a reason other than a timeout, which ended the
    run."""


@dataclass
class RunReport:
    """What one run took and decided, and what it cost."""

    start: datetime
    end: datetime
    run_id: int | None = None
    windows: Counter[WindowOutcome] = field(default_factory=Counter[WindowOutcome])
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    blocks: int = 0
    pruned_calls: int = 0

    def add_usage(self, usage: Usage | None) -> None:
        if usage is not None:
            self.input_tokens += usage.prompt_tokens
            self.output_tokens += usage.completion_tokens
            self.cost += usage.cost

    @property
    def totals(self) -> RunTotals:
        return RunTotals(self.windows, self.input_tokens, self.output_tokens, self.cost)


def classify_once(
    conn: sqlite3.Connection, client: ModelClient, *, now: datetime
) -> RunReport | None:
    """Label every settled classification window without a ledger row, and return the run's
    report, or None when nothing has settled."""
    projection = projection_state(conn)
    if not projection.current:
        raise SignalsOutdated(
            f"signals were projected with projection v{projection.stored}, before this code's"
            f" v{projection.code}, and may still hold secrets; run `computer-history"
            " rebuild-signals` first"
        )
    span = settled_range(conn, now)
    if span is None:
        return None
    report = RunReport(*span)
    pending = pending_windows(conn, *span)
    if not pending:
        return report
    report.run_id = start_run(
        conn,
        started_at=now,
        range_start=span[0],
        range_end=span[1],
        model=MODEL,
        digest_version=DIGEST_VERSION,
    )
    began = time.monotonic()
    status, error = RunStatus.FAILED, None
    with unit(log, "classification run finished", failed=(ClassifyFailed,)) as summary:
        try:
            report.pruned_calls = prune_calls(conn, now - CALL_RETENTION)
            for day in _local_days(pending):
                _classify_day(conn, client, report, day, now)
            status = RunStatus.COMPLETED
        except ModelCallFailed as exc:
            report.add_usage(exc.usage)
            error = type(exc).__name__
        except BaseException as exc:
            error = type(exc).__name__
            raise
        finally:
            finish_run(
                conn,
                report.run_id,
                finished_at=now + timedelta(seconds=time.monotonic() - began),
                status=status,
                totals=report.totals,
                error=error,
            )
            summary.add(**_run_summary(report, error))
        if status is not RunStatus.COMPLETED:
            raise ClassifyFailed(
                f"a model call failed ({error}); {report.windows.total()} of {len(pending)}"
                " windows decided, the rest left for the next run"
            )
    return report


def _classify_day(
    conn: sqlite3.Connection,
    client: ModelClient,
    report: RunReport,
    day: Sequence[datetime],
    now: datetime,
) -> None:
    activities = observe_windows(conn, day)
    without_call = [DecidedWindow(a.start, a.outcome) for a in activities if a.outcome]
    _record(conn, report, without_call, now)
    for batch in _batches([a for a in activities if a.outcome is None]):
        _record(conn, report, _label_batch(conn, client, report, batch, now), now)


def _label_batch(
    conn: sqlite3.Connection,
    client: ModelClient,
    report: RunReport,
    batch: Sequence[WindowActivity],
    now: datetime,
) -> list[DecidedWindow]:
    """The batch's windows decided by the model: a timed-out call or a malformed reply is asked
    again once, then one call per window, and a window still without a valid label is failed."""
    lists = _Lists(listed_projects(conn), active_work_types(conn))
    for _ in range(BATCH_ATTEMPTS):
        decided = _ask(conn, client, report, batch, lists, now)
        if decided is not None:
            return decided
    if len(batch) == 1:
        return [DecidedWindow(batch[0].start, WindowOutcome.FAILED)]
    split: list[DecidedWindow] = []
    for activity in batch:
        alone = _ask(conn, client, report, [activity], lists, now)
        split += alone or [DecidedWindow(activity.start, WindowOutcome.FAILED)]
    return split


@dataclass(frozen=True)
class _Lists:
    """The projects and work types one batch's calls offer the model."""

    projects: Sequence[ListedProject]
    work_types: Sequence[ActiveWorkType]

    @property
    def project_ids(self) -> dict[str, int]:
        return {p.name: p.id for p in self.projects}

    @property
    def work_type_ids(self) -> dict[str, int]:
        return {w.name: w.id for w in self.work_types}


def _ask(
    conn: sqlite3.Connection,
    client: ModelClient,
    report: RunReport,
    windows: Sequence[WindowActivity],
    lists: _Lists,
    now: datetime,
) -> list[DecidedWindow] | None:
    """The windows decided from one call, or None when it timed out or its reply was
    malformed."""
    request = build_request(windows, lists.projects, lists.work_types)
    audit = _CallAudit(conn, report, windows, stored_prompt(request), now)
    report.calls += 1
    try:
        reply = client.complete(request)
    except ModelCallFailed as exc:
        audit.write(None, exc.usage, type(exc).__name__, str(exc))
        if not isinstance(exc, ModelTimeout):
            raise
        report.add_usage(exc.usage)
        return None
    report.add_usage(reply.usage)
    projects, work_types = lists.project_ids, lists.work_type_ids
    keys = [window_key(activity.start) for activity in windows]
    try:
        parsed = parse_labels(
            reply.text,
            cut_off=reply.cut_off,
            windows=keys,
            projects=list(projects),
            work_types=list(work_types),
        )
    except InvalidReply as exc:
        audit.write(reply.text, reply.usage, exc.rejection.value)
        return None
    rejected = tuple(
        f"{answer.value}: {key}" for key, answer in parsed.items() if isinstance(answer, Rejection)
    )
    call_id = audit.write(reply.text, reply.usage, rejected=rejected)
    return [
        _decided(report, call_id, activity.start, key, parsed[key], projects, work_types)
        for activity, key in zip(windows, keys, strict=True)
    ]


def _decided(
    report: RunReport,
    call_id: int,
    start: datetime,
    key: str,
    answer: ParsedLabel | Rejection,
    projects: Mapping[str, int],
    work_types: Mapping[str, int],
) -> DecidedWindow:
    if isinstance(answer, Rejection):
        log.debug(
            "window rejected",
            extra=fields(
                classification_run=report.run_id,
                call=call_id,
                window_start=key,
                error=answer.value,
            ),
        )
        return DecidedWindow(start, WindowOutcome.FAILED)
    label = WindowLabel(
        None if answer.project is None else projects[answer.project],
        None if answer.work_type is None else work_types[answer.work_type],
        answer.confidence,
        answer.summary,
        answer.tags,
    )
    log.debug(
        "window labelled",
        extra=fields(
            classification_run=report.run_id,
            call=call_id,
            window_start=key,
            model=MODEL,
            confidence=answer.confidence,
            project_id=label.project_id,
            work_type_id=label.work_type_id,
        ),
    )
    return DecidedWindow(start, WindowOutcome.LABELLED, label)


class _CallAudit:
    """Writes one model call's row and its log record, naming the run and the call."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        report: RunReport,
        batch: Sequence[WindowActivity],
        prompt: str,
        now: datetime,
    ) -> None:
        if report.run_id is None:
            raise RuntimeError("a model call outside a run")
        self._conn, self._run_id, self._now = conn, report.run_id, now
        self._starts = tuple(activity.start for activity in batch)
        self._prompt = prompt
        self._began = time.monotonic()

    def write(
        self,
        reply: str | None,
        usage: Usage | None,
        error: str | None = None,
        detail: str = "",
        *,
        rejected: Sequence[str] = (),
    ) -> int:
        """Record the call: a failed call or malformed reply with its error, an answered one
        with the windows its reply left without a valid label."""
        latency_ms = round((time.monotonic() - self._began) * 1000)
        call_id = insert_call(
            self._conn,
            ClassificationCall(
                self._run_id,
                self._starts,
                self._prompt,
                reply,
                tuple(rejected) if error is None else (f"{error}: {detail}" if detail else error,),
                None if usage is None else usage.prompt_tokens,
                None if usage is None else usage.completion_tokens,
                None if usage is None else usage.cost,
                latency_ms,
                MODEL,
                DIGEST_VERSION,
                self._now,
            ),
        )
        record: Fields = {
            "classification_run": self._run_id,
            "call": call_id,
            "windows": len(self._starts),
            "duration_ms": latency_ms,
        }
        if usage is not None:
            record |= {
                "input_tokens": usage.prompt_tokens,
                "output_tokens": usage.completion_tokens,
                "cost_usd": usage.cost,
            }
        if error is None:
            if rejected:
                record["rejected"] = len(rejected)
            log.debug("model call answered", extra=fields(**record))
            return call_id
        record["error"] = error
        if reply is None:
            log.warning("model call failed", extra=fields(**record))
        else:
            log.warning("model reply rejected", extra=fields(**record))
        return call_id


def _record(
    conn: sqlite3.Connection, report: RunReport, windows: Sequence[DecidedWindow], now: datetime
) -> None:
    if report.run_id is None:
        raise RuntimeError("windows recorded outside a run")
    report.blocks += record_windows(conn, report.run_id, windows, now=now)
    report.windows.update(window.outcome for window in windows)


def _local_days(starts: Sequence[datetime]) -> Iterator[list[datetime]]:
    day: list[datetime] = []
    for start in starts:
        if day and start.astimezone().date() != day[-1].astimezone().date():
            yield day
            day = []
        day.append(start)
    if day:
        yield day


def _batches(activities: Sequence[WindowActivity]) -> Iterator[list[WindowActivity]]:
    """Up to six classifiable windows per batch, a new one after a gap over 30 minutes."""
    batch: list[WindowActivity] = []
    for activity in activities:
        gap = activity.start - batch[-1].start - CLASSIFICATION_WINDOW if batch else None
        if batch and (len(batch) == MAX_BATCH_WINDOWS or (gap is not None and gap > MAX_BATCH_GAP)):
            yield batch
            batch = []
        batch.append(activity)
    if batch:
        yield batch


def _run_summary(report: RunReport, error: str | None) -> Fields:
    summary: Fields = {
        "classification_run": report.run_id,
        "windows": report.windows.total(),
        "labelled": report.windows[WindowOutcome.LABELLED],
        "afk": report.windows[WindowOutcome.AFK],
        "empty": report.windows[WindowOutcome.EMPTY],
        "unobserved": report.windows[WindowOutcome.UNOBSERVED],
        "failed": report.windows[WindowOutcome.FAILED],
        "blocks": report.blocks,
        "calls": report.calls,
        "pruned_calls": report.pruned_calls,
        "input_tokens": report.input_tokens,
        "output_tokens": report.output_tokens,
        "cost_usd": report.cost,
    }
    if error is not None:
        summary["error"] = error
    return summary
