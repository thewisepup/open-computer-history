from __future__ import annotations

import logging
import sqlite3
import time
from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta

from computer_history.classify.audit import stored_prompt
from computer_history.classify.client import MODEL, ModelCallFailed, ModelClient, Usage
from computer_history.classify.digest import DIGEST_VERSION, window_key
from computer_history.classify.labels import InvalidReply, parse_labels
from computer_history.classify.prompt import MAX_BATCH_WINDOWS, build_request, project_choices
from computer_history.classify.proposals import MAX_PROPOSALS_PER_RUN, Attribution, attribute
from computer_history.classify.spend import (
    Capped,
    SpendCap,
    call_estimate,
    capped_until,
    current_cap,
    first_cap_of_period,
    limit_reached,
    spend,
)
from computer_history.classify.startup import (
    STARTUP_GRACE,
    GateWait,
    StartupGate,
    startup_gate,
)
from computer_history.classify.windows import (
    SettledSpan,
    SourceHealth,
    WindowActivity,
    observe_windows,
    pending_windows,
    settled_range,
)
from computer_history.failures import CommandFailed
from computer_history.host import Host, HostError
from computer_history.logs import Fields, Outcome, fields, unit
from computer_history.sources import projection_state
from computer_history.store import (
    CLASSIFICATION_WINDOW,
    CapLimit,
    ClassificationCall,
    DecidedWindow,
    RunStatus,
    RunTotals,
    WindowLabel,
    WindowOutcome,
    active_work_types,
    finish_run,
    insert_call,
    late_windows,
    listed_projects,
    record_run_totals,
    record_windows,
    reopen_capped_windows,
    start_run,
)

MAX_BATCH_GAP = timedelta(minutes=30)

log = logging.getLogger(__name__)


class SignalsOutdated(CommandFailed):
    """Stored signals were projected before this code's projection version, so they may still
    hold secrets."""


class ClassifyFailed(CommandFailed):
    """A model call brought back no reply, which ended the run."""


class FailedAfterStart(ClassifyFailed):
    """A model call brought back no reply in the first minutes after a start or wake, which ends
    the run without counting toward the failure streak."""


@dataclass
class RunReport:
    """What one run took, decided and cost."""

    span: SettledSpan
    run_id: int | None = None
    windows: Counter[WindowOutcome] = field(default_factory=Counter[WindowOutcome])
    taken_again: frozenset[datetime] = frozenset()
    without: Counter[str] = field(default_factory=Counter[str])
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost: float = 0.0
    blocks: int = 0
    capped: Capped | None = None
    proposed: int = 0
    proposals_refused: int = 0

    def add_usage(self, usage: Usage | None) -> None:
        if usage is not None:
            self.input_tokens += usage.prompt_tokens
            self.output_tokens += usage.completion_tokens
            self.cost += usage.cost

    @property
    def start(self) -> datetime:
        return self.span.start

    @property
    def end(self) -> datetime:
        return self.span.end

    @property
    def totals(self) -> RunTotals:
        return RunTotals(self.windows, self.input_tokens, self.output_tokens, self.cost)


def classify_once(
    conn: sqlite3.Connection,
    client: ModelClient,
    host: Host,
    *,
    now: datetime,
    health: SourceHealth,
    horizon: timedelta,
    cap: SpendCap,
) -> RunReport | StartupGate | None:
    """Label the settled windows still to do (capped ones again unless the cap still holds), then
    those late data has reached, and return the run's report, the startup gate while it waits,
    or None when nothing has settled."""
    projection = projection_state(conn)
    if not projection.current:
        raise SignalsOutdated(
            f"signals were projected with projection v{projection.stored}, before this code's"
            f" v{projection.code}, and may still hold secrets; run `computer-history"
            " rebuild-signals` first"
        )
    gate = startup_gate(conn, now, health)
    if gate.waiting:
        log.info(
            "classification waiting for the startup gate",
            extra=fields(
                waits_for_spool=GateWait.SPOOL in gate.waits,
                waits_for_activitywatch=GateWait.ACTIVITYWATCH in gate.waits,
            ),
        )
        return gate
    capped = current_cap(conn, cap, now)
    if capped is None:
        reopen_capped_windows(conn)
    span = settled_range(conn, now, health, gate.since, horizon)
    if span is None:
        return None
    fresh = pending_windows(conn, span.start, span.end)
    late = late_windows(conn, span.start, span.end)
    report = RunReport(span, taken_again=frozenset(late), capped=capped)
    if not fresh and not late:
        return report
    report.run_id = start_run(
        conn,
        started_at=now,
        range_start=span.start,
        range_end=span.end,
        model=MODEL,
        digest_version=DIGEST_VERSION,
    )
    began = time.monotonic()
    status, error, notify = RunStatus.FAILED, None, False
    with unit(log, "classification run finished", failed=(ClassifyFailed,)) as summary:
        try:
            for work in (fresh, late):
                for day in reversed(list(_local_days(work))):
                    _classify_day(conn, client, report, day, now, cap)
            status = RunStatus.COMPLETED
            if report.capped is not None:
                notify = first_cap_of_period(conn, report.capped.limit, now)
                status, error = RunStatus.CAPPED, report.capped.limit.value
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
            summary.add(**_run_summary(report, status, error))
        if status is RunStatus.FAILED:
            message = (
                f"a model call failed ({error}); {report.windows.total()} of"
                f" {len(fresh) + len(late)} windows decided, the rest left for the next run"
            )
            if gate.just_started(now):
                minutes = STARTUP_GRACE.seconds // 60
                raise FailedAfterStart(
                    f"{message} (in the first {minutes} minutes after a start or wake)"
                )
            raise ClassifyFailed(message)
    if report.capped is not None and notify:
        _notify_capped(host, report.capped, cap)
    return report


def _classify_day(
    conn: sqlite3.Connection,
    client: ModelClient,
    report: RunReport,
    day: Sequence[datetime],
    now: datetime,
    cap: SpendCap,
) -> None:
    activities = observe_windows(conn, day)
    without_call = [DecidedWindow(a.start, a.outcome) for a in activities if a.outcome]
    _record(conn, report, without_call, now)
    for batch in _batches([a for a in activities if a.outcome is None]):
        estimate = call_estimate(conn, len(batch), now)
        if report.capped is None:
            limit = limit_reached(cap, spend(conn, now), estimate)
            report.capped = None if limit is None else Capped(limit, capped_until(limit, now))
        if report.capped is not None:
            capped = [DecidedWindow(a.start, WindowOutcome.CAPPED) for a in batch]
            _record(conn, report, capped, now)
            continue
        try:
            decided = _label_batch(conn, client, report, batch, now)
        except ModelCallFailed as exc:
            if exc.usage is None:
                report.cost += estimate
            raise
        _record(conn, report, decided, now)


def _label_batch(
    conn: sqlite3.Connection,
    client: ModelClient,
    report: RunReport,
    batch: Sequence[WindowActivity],
    now: datetime,
) -> list[DecidedWindow]:
    choices, types = project_choices(listed_projects(conn)), active_work_types(conn)
    projects = {choice: p.id for choice, p in choices.items()}
    work_types = {w.name: w.id for w in types}
    request = build_request(batch, choices, types)
    if report.run_id is None:
        raise RuntimeError("a model call outside a run")
    audit = _CallAudit(conn, report.run_id, batch, stored_prompt(request), now)
    report.calls += 1
    try:
        reply = client.complete(request)
    except Exception as exc:
        failed = exc if isinstance(exc, ModelCallFailed) else None
        audit.write(
            None,
            None if failed is None else failed.usage,
            type(exc).__name__,
            "" if failed is None else str(failed),
        )
        raise
    report.add_usage(reply.usage)
    keys = [window_key(activity.start) for activity in batch]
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
        return [DecidedWindow(activity.start, WindowOutcome.FAILED) for activity in batch]
    call_id = audit.write(reply.text, reply.usage)
    decided: list[DecidedWindow] = []
    for activity, key in zip(batch, keys, strict=True):
        label = parsed[key]
        attribution = attribute(
            conn,
            label,
            projects,
            may_propose=report.proposed < MAX_PROPOSALS_PER_RUN,
            now=now,
        )
        _count_proposal(report, attribution, call_id, key)
        window_label = WindowLabel(
            attribution.project_id,
            None if label.work_type is None else work_types[label.work_type],
            label.confidence,
            label.summary,
            label.tags,
        )
        log.debug(
            "window labelled",
            extra=fields(
                classification_run=report.run_id,
                call=call_id,
                window_start=key,
                model=MODEL,
                confidence=label.confidence,
                project_id=window_label.project_id,
                work_type_id=window_label.work_type_id,
            ),
        )
        decided.append(DecidedWindow(activity.start, WindowOutcome.LABELLED, window_label))
    return decided


def _count_proposal(report: RunReport, attribution: Attribution, call_id: int, key: str) -> None:
    """Count the window's proposal on the report and log it by id, never by its text."""
    if attribution.proposed:
        report.proposed += 1
        log.debug(
            "project proposed",
            extra=fields(
                classification_run=report.run_id,
                call=call_id,
                window_start=key,
                project_id=attribution.project_id,
            ),
        )
    elif attribution.refused is not None:
        report.proposals_refused += 1
        log.debug(
            "project proposal refused",
            extra=fields(
                classification_run=report.run_id,
                call=call_id,
                window_start=key,
                refused=attribution.refused.value,
            ),
        )


class _CallAudit:
    """Writes one model call's row and, unless the call failed, its log record naming the run
    and the call."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        run_id: int,
        batch: Sequence[WindowActivity],
        prompt: str,
        now: datetime,
    ) -> None:
        self._conn, self._run_id, self._now = conn, run_id, now
        self._starts = tuple(activity.start for activity in batch)
        self._prompt = prompt
        self._began = time.monotonic()

    def write(
        self,
        reply: str | None,
        usage: Usage | None,
        error: str | None = None,
        detail: str = "",
    ) -> int:
        latency_ms = round((time.monotonic() - self._began) * 1000)
        call_id = insert_call(
            self._conn,
            ClassificationCall(
                self._run_id,
                self._starts,
                self._prompt,
                reply,
                () if error is None else (f"{error}: {detail}" if detail else error,),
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
            log.debug("model call answered", extra=fields(**record))
        elif reply is not None:
            record["error"] = error
            log.warning("model reply rejected", extra=fields(**record))
        return call_id


def _record(
    conn: sqlite3.Connection, report: RunReport, windows: Sequence[DecidedWindow], now: datetime
) -> None:
    if report.run_id is None:
        raise RuntimeError("windows recorded outside a run")
    windows = [
        replace(window, missing_streams=report.span.missing_streams(window.start))
        for window in windows
    ]
    report.blocks += record_windows(
        conn, report.run_id, windows, now=now, replacing=report.taken_again
    )
    report.windows.update(window.outcome for window in windows)
    report.without.update(stream for window in windows for stream in window.missing_streams)
    record_run_totals(conn, report.run_id, report.totals)


def _notify_capped(host: Host, capped: Capped, cap: SpendCap) -> None:
    limit = cap.daily_usd if capped.limit is CapLimit.DAILY else cap.monthly_usd
    message = (
        f"Classification paused: the ${limit:.2f} {capped.limit.value} spend cap is reached."
        f" It resumes {capped.until.astimezone():%Y-%m-%d %H:%M}."
    )
    try:
        host.notify(message)
    except HostError as exc:
        log.warning("notification not shown", extra=fields(error=str(exc)))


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


def _run_summary(report: RunReport, status: RunStatus, error: str | None) -> Fields:
    summary: Fields = {
        "classification_run": report.run_id,
        "windows": report.windows.total(),
        "labelled": report.windows[WindowOutcome.LABELLED],
        "afk": report.windows[WindowOutcome.AFK],
        "empty": report.windows[WindowOutcome.EMPTY],
        "unobserved": report.windows[WindowOutcome.UNOBSERVED],
        "failed": report.windows[WindowOutcome.FAILED],
        "capped": report.windows[WindowOutcome.CAPPED],
        "taken_again": len(report.taken_again),
        "blocks": report.blocks,
        "calls": report.calls,
        "proposed": report.proposed,
        "proposals_refused": report.proposals_refused,
        "input_tokens": report.input_tokens,
        "output_tokens": report.output_tokens,
        "cost_usd": report.cost,
    }
    if status is RunStatus.CAPPED:
        summary["outcome"] = Outcome.CAPPED
    if error is not None:
        summary["error"] = error
    return summary
