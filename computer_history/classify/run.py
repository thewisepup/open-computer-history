from __future__ import annotations

import logging
import sqlite3
import time
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from enum import Enum

from computer_history.classify.audit import record_call, stored_prompt
from computer_history.classify.client import (
    MODEL,
    ModelCallFailed,
    ModelClient,
    ModelTimeout,
    ModelUnreachable,
    Usage,
)
from computer_history.classify.digest import DIGEST_VERSION, window_key
from computer_history.classify.labels import (
    NO_PROJECT,
    NO_WORK_TYPE,
    InvalidReply,
    ParsedLabel,
    Rejection,
    parse_labels,
)
from computer_history.classify.prompt import MAX_BATCH_WINDOWS, Hint, build_request, project_choices
from computer_history.classify.proposals import MAX_PROPOSALS_PER_RUN, Attribution, attribute
from computer_history.classify.signals import require_current_signals
from computer_history.classify.spend import (
    Capped,
    SpendCap,
    call_estimate,
    capped_until,
    current_cap,
    first_cap_of_period,
    fresh_reserve,
    limit_reached,
    period_start,
    relabel_cap,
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
    captured_text,
    observe_windows,
    pending_windows,
    settled_range,
)
from computer_history.failures import CommandFailed
from computer_history.host import HostError, Notifier
from computer_history.logs import Fields, Outcome, fields, unit
from computer_history.store.classification import (
    CLASSIFICATION_WINDOW,
    ActiveWorkType,
    BootstrapRelabel,
    CapLimit,
    DecidedWindow,
    ListedProject,
    ProjectStatus,
    RunStatus,
    RunTotals,
    WindowLabel,
    WindowOutcome,
    active_work_types,
    bootstrap_done_from,
    bootstrap_relabel,
    finish_run,
    late_windows,
    ledger_rows,
    listed_projects,
    record_run_totals,
    record_windows,
    relabel_windows,
    reopen_capped_windows,
    start_bootstrap,
    start_run,
)

BATCH_ATTEMPTS = 2
FAILURES_AFTER_START = (ModelTimeout, ModelUnreachable)
MAX_BATCH_GAP = timedelta(minutes=30)

log = logging.getLogger(__name__)


class ClassifyFailed(CommandFailed):
    """A model call failed in a way that ended the run."""


class FailedAfterStart(ClassifyFailed):
    """A model call timed out or could not reach OpenRouter in the first minutes after a start or
    wake, while the network may not be back, which ends the run without counting toward the
    failure streak."""


@dataclass
class RunReport:
    """What one run took, decided and cost."""

    span: SettledSpan
    run_id: int | None = None
    windows: Counter[WindowOutcome] = field(default_factory=Counter[WindowOutcome])
    taken_again: frozenset[datetime] = frozenset()
    relabelling: dict[datetime, tuple[str, ...]] = field(
        default_factory=dict[datetime, tuple[str, ...]]
    )
    relabelled: int = 0
    relabel_paused: bool = False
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
    host: Notifier,
    *,
    now: datetime,
    health: SourceHealth,
    horizon: timedelta,
    cap: SpendCap,
    text_budget: int,
) -> RunReport | StartupGate | None:
    """Label the settled windows still to do (capped ones again unless the cap still holds), then
    those late data has reached, then the bootstrap re-label's under what the cap leaves, and
    return the run's report, the startup gate while it waits, or None when nothing has settled."""
    require_current_signals(conn)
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
    capped = _reopen_unless_capped(conn, cap, now)
    span = settled_range(conn, now, health, gate.since, now - horizon)
    if span is None:
        return None
    fresh = pending_windows(conn, span.start, span.end)
    fresh_starts = set(fresh)
    late = [s for s in late_windows(conn, span.start, span.end) if s not in fresh_starts]
    report = RunReport(span, taken_again=frozenset(late), capped=capped)
    bootstrap = _bootstrap(conn, now)
    if not fresh and not late and (bootstrap is None or capped is not None):
        return report
    return _run(
        conn,
        client,
        host,
        report,
        (fresh, late),
        now=now,
        cap=cap,
        text_budget=text_budget,
        just_started=gate.just_started(now),
        left="the rest left for the next run",
        bootstrap=bootstrap,
    )


def classify_range(
    conn: sqlite3.Connection,
    client: ModelClient,
    host: Notifier,
    *,
    start: datetime,
    end: datetime,
    now: datetime,
    health: SourceHealth,
    cap: SpendCap,
    text_budget: int,
) -> RunReport | None:
    """Label the settled windows still to do from start to end, or None when none has settled."""
    require_current_signals(conn)
    capped = _reopen_unless_capped(conn, cap, now)
    since = startup_gate(conn, now, health).since
    settled = settled_range(conn, now, health, since, start)
    if settled is None or min(end, settled.end) <= settled.start:
        return None
    span = SettledSpan(settled.start, min(end, settled.end), settled.missing_since)
    fresh = pending_windows(conn, span.start, span.end)
    report = RunReport(span, capped=capped)
    if not fresh:
        return report
    return _run(
        conn,
        client,
        host,
        report,
        (fresh,),
        now=now,
        cap=cap,
        text_budget=text_budget,
        just_started=False,
        left="the rest still to do, for classify-backfill again",
    )


def _reopen_unless_capped(conn: sqlite3.Connection, cap: SpendCap, now: datetime) -> Capped | None:
    """The cap holding now, or None after reopening the capped windows."""
    capped = current_cap(conn, cap, now)
    if capped is None:
        reopen_capped_windows(conn)
    return capped


def _run(
    conn: sqlite3.Connection,
    client: ModelClient,
    host: Notifier,
    report: RunReport,
    work: Sequence[Sequence[datetime]],
    *,
    now: datetime,
    cap: SpendCap,
    text_budget: int,
    just_started: bool,
    left: str,
    bootstrap: BootstrapRelabel | None = None,
) -> RunReport:
    """Record a run deciding each list of windows in turn, newest day first, each day oldest
    first, then the bootstrap re-label's windows under what the cap leaves."""
    span = report.span
    report.run_id = start_run(
        conn,
        started_at=now,
        range_start=span.start,
        range_end=span.end,
        model=MODEL,
        digest_version=DIGEST_VERSION,
        text_budget=text_budget,
    )
    began = time.monotonic()
    status, error, notify = RunStatus.FAILED, None, False
    failure: ModelCallFailed | None = None
    with unit(log, "classification run finished", failed=(ClassifyFailed,)) as summary:
        try:
            for windows in work:
                for day in reversed(list(_local_days(windows))):
                    _classify_day(conn, client, report, day, now, cap, text_budget)
            if bootstrap is not None and report.capped is None:
                _relabel(conn, client, report, bootstrap, now, cap, text_budget)
            status = RunStatus.COMPLETED
            if report.capped is not None:
                notify = first_cap_of_period(conn, report.capped.limit, now)
                status, error = RunStatus.CAPPED, report.capped.limit.value
        except ModelCallFailed as exc:
            report.add_usage(exc.usage)
            failure, error = exc, type(exc).__name__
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
                f" {sum(map(len, work)) + len(report.relabelling)} windows decided, {left}"
            )
            if just_started and isinstance(failure, FAILURES_AFTER_START):
                minutes = STARTUP_GRACE.seconds // 60
                raise FailedAfterStart(
                    f"{message} (in the first {minutes} minutes after a start or wake)"
                )
            raise ClassifyFailed(message)
    if report.capped is not None and notify:
        _notify_capped(host, report.capped, cap)
    return report


def _bootstrap(conn: sqlite3.Connection, now: datetime) -> BootstrapRelabel | None:
    """The bootstrap re-label still to do, started by this run if it was only queued."""
    bootstrap = bootstrap_relabel(conn)
    if bootstrap is not None and bootstrap.started_at is None:
        bootstrap = start_bootstrap(conn, now=now)
        log.info(
            "bootstrap re-label started",
            extra=fields(
                through_run=bootstrap.through_run,
                bootstrap_finished=bootstrap.finished_at is not None,
            ),
        )
    return None if bootstrap is None or bootstrap.finished_at is not None else bootstrap


def _relabel(
    conn: sqlite3.Connection,
    client: ModelClient,
    report: RunReport,
    bootstrap: BootstrapRelabel,
    now: datetime,
    cap: SpendCap,
    text_budget: int,
) -> None:
    """Label again the bootstrap's windows a local day at a time from the newest, each day marked
    done once all of it went through, pausing before a call would eat into the cap's reserve for
    fresh windows."""
    start, end, through_run = bootstrap.range_start, bootstrap.done_from, bootstrap.through_run
    if start is None or end is None or through_run is None:
        return
    reserve = fresh_reserve(conn, now)
    limits = relabel_cap(cap, reserve, now)
    while end > start:
        day_start = period_start(CapLimit.DAILY, end - timedelta(microseconds=1))
        windows = relabel_windows(conn, through_run, day_start, end)
        report.relabelling.update((w.start, w.missing_streams) for w in windows)
        day = [w.start for w in windows]
        if not _relabel_day(conn, client, report, day, now, limits, through_run, text_budget):
            report.relabel_paused = True
            log.info(
                "bootstrap re-label paused to keep the reserve for fresh windows",
                extra=fields(
                    classification_run=report.run_id,
                    cost_usd=reserve.fresh_daily_usd + reserve.call_usd,
                ),
            )
            return
        bootstrap_done_from(conn, day_start, now=now)
        end = day_start
    log.info("bootstrap re-label done", extra=fields(classification_run=report.run_id))


def _relabel_day(
    conn: sqlite3.Connection,
    client: ModelClient,
    report: RunReport,
    day: Sequence[datetime],
    now: datetime,
    limits: SpendCap,
    through_run: int,
    text_budget: int,
) -> bool:
    """Label the day's windows again, False once a call would cross the limits."""
    activities = observe_windows(conn, day)
    without_call = [DecidedWindow(a.start, a.outcome) for a in activities if a.outcome]
    _record(conn, report, without_call, now)
    for batch in classification_batches([a for a in activities if a.outcome is None]):
        estimate = call_estimate(conn, len(batch), now)
        if limit_reached(limits, spend(conn, now), estimate) is not None:
            return False
        _label_batch(conn, client, report, batch, now, text_budget, hint_after=through_run)
    return True


def _classify_day(
    conn: sqlite3.Connection,
    client: ModelClient,
    report: RunReport,
    day: Sequence[datetime],
    now: datetime,
    cap: SpendCap,
    text_budget: int,
) -> None:
    activities = observe_windows(conn, day)
    without_call = [DecidedWindow(a.start, a.outcome) for a in activities if a.outcome]
    _record(conn, report, without_call, now)
    for batch in classification_batches([a for a in activities if a.outcome is None]):
        estimate = call_estimate(conn, len(batch), now)
        if report.capped is None:
            limit = limit_reached(cap, spend(conn, now), estimate)
            report.capped = None if limit is None else Capped(limit, capped_until(limit, now))
        if report.capped is not None:
            capped = [DecidedWindow(a.start, WindowOutcome.CAPPED) for a in batch]
            _record(conn, report, capped, now)
            continue
        _label_batch(conn, client, report, batch, now, text_budget)


def _label_batch(
    conn: sqlite3.Connection,
    client: ModelClient,
    report: RunReport,
    batch: Sequence[WindowActivity],
    now: datetime,
    text_budget: int,
    *,
    hint_after: int | None = None,
) -> None:
    """Record the batch's windows, each labelled or failed after the retries the glossary's
    window attempt describes, the hint read only from windows decided after the given run."""
    asker = _Asker(conn, client, report, now, text_budget, hint_after)
    for attempt in range(BATCH_ATTEMPTS):
        answer = asker.ask(batch, retry_left=attempt < BATCH_ATTEMPTS - 1 or len(batch) > 1)
        if isinstance(answer, list):
            _record(conn, report, answer, now)
            return
        if answer is _Miss.CUT_OFF:
            break
    if len(batch) == 1:
        _record(conn, report, [DecidedWindow(batch[0].start, WindowOutcome.FAILED)], now)
        return
    split: list[DecidedWindow] = []
    try:
        for activity in batch:
            answer = asker.ask([activity], retry_left=False)
            split += (
                answer
                if isinstance(answer, list)
                else [DecidedWindow(activity.start, WindowOutcome.FAILED)]
            )
    except ModelCallFailed:
        _record(conn, report, split, now)
        raise
    _record(conn, report, split, now)


class _Miss(Enum):
    TIMED_OUT = "timed-out"
    MALFORMED = "malformed"
    CUT_OFF = "cut-off"


class _Asker:
    """One batch's model calls, ending the run when a timeout would spend a window's attempt
    before any of them answered."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        client: ModelClient,
        report: RunReport,
        now: datetime,
        text_budget: int,
        hint_after: int | None,
    ) -> None:
        if report.run_id is None:
            raise RuntimeError("a model call outside a run")
        self._conn, self._client, self._report, self._now = conn, client, report, now
        self._text_budget = text_budget
        self._hint_after = hint_after
        self._run_id = report.run_id
        self._choices = project_choices(listed_projects(conn))
        self._work_types = active_work_types(conn)
        self._answered = False

    def ask(
        self, windows: Sequence[WindowActivity], *, retry_left: bool
    ) -> list[DecidedWindow] | _Miss:
        """The windows decided from one call, or why it decided none."""
        captures = captured_text(self._conn, windows)
        if captures.unmatched:
            log.debug(
                "captured text skipped: its app was not in front",
                extra=fields(
                    classification_run=self._run_id,
                    windows=len(windows),
                    skipped=captures.unmatched,
                ),
            )
        request = build_request(
            windows,
            captures.by_window,
            self._choices,
            self._work_types,
            text_budget=self._text_budget,
            hint=_previous_label(
                self._conn, windows[0].start, self._choices, self._work_types, self._hint_after
            ),
        )
        audit = _CallAudit(self._conn, self._run_id, windows, stored_prompt(request), self._now)
        self._report.calls += 1
        try:
            reply = self._client.complete(request)
        except ModelTimeout as exc:
            self._count_unpriced(exc, len(windows))
            if not retry_left and not self._answered:
                audit.write(None, exc.usage, type(exc).__name__, str(exc))
                raise
            audit.write(
                None,
                exc.usage,
                type(exc).__name__,
                str(exc),
                retried=retry_left,
                fails_windows=not retry_left,
            )
            self._report.add_usage(exc.usage)
            return _Miss.TIMED_OUT
        except Exception as exc:
            failed = exc if isinstance(exc, ModelCallFailed) else None
            if failed is not None:
                self._count_unpriced(failed, len(windows))
            audit.write(
                None,
                None if failed is None else failed.usage,
                type(exc).__name__,
                "" if failed is None else str(failed),
            )
            raise
        self._answered = True
        self._report.add_usage(reply.usage)
        projects = {choice: p.id for choice, p in self._choices.items()}
        work_types = {w.name: w.id for w in self._work_types}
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
            cut_off = exc.rejection is Rejection.CUT_OFF
            retried = retry_left and (not cut_off or len(windows) > 1)
            audit.write(reply.text, reply.usage, exc.rejection.value, retried=retried)
            return _Miss.CUT_OFF if cut_off else _Miss.MALFORMED
        rejected = tuple(
            f"{answer.value}: {key}"
            for key, answer in parsed.items()
            if isinstance(answer, Rejection)
        )
        call_id = audit.write(reply.text, reply.usage, rejected=rejected)
        return [
            self._decided(call_id, activity.start, key, parsed[key], projects, work_types)
            for activity, key in zip(windows, keys, strict=True)
        ]

    def _count_unpriced(self, failed: ModelCallFailed, windows: int) -> None:
        """Count a failed call that reported no cost at its estimate, so the spend cap sees it."""
        if failed.usage is None:
            self._report.cost += call_estimate(self._conn, windows, self._now)

    def _decided(
        self,
        call_id: int,
        start: datetime,
        key: str,
        answer: ParsedLabel | Rejection,
        projects: Mapping[str, int],
        work_types: Mapping[str, int],
    ) -> DecidedWindow:
        """The window's outcome, a proposal made only for a window that is labelled."""
        report = self._report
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
        attribution = attribute(
            self._conn,
            answer,
            projects,
            may_propose=report.proposed < MAX_PROPOSALS_PER_RUN,
            now=self._now,
        )
        _count_proposal(report, attribution, call_id, key)
        label = WindowLabel(
            attribution.project_id,
            None if answer.work_type is None else work_types[answer.work_type],
            answer.confidence,
            answer.summary,
            answer.tags,
        )
        _log_labelled(report, call_id, key, label)
        return DecidedWindow(start, WindowOutcome.LABELLED, label)


def _log_labelled(report: RunReport, call_id: int, key: str, label: WindowLabel) -> None:
    log.debug(
        "window labelled",
        extra=fields(
            classification_run=report.run_id,
            call=call_id,
            window_start=key,
            model=MODEL,
            confidence=label.confidence,
            project_id=label.project_id,
            work_type_id=label.work_type_id,
        ),
    )


def _previous_label(
    conn: sqlite3.Connection,
    start: datetime,
    projects: Mapping[str, ListedProject],
    work_types: Sequence[ActiveWorkType],
    decided_after: int | None,
) -> Hint | None:
    """The project and work type of the last window labelled in the half hour before the start
    (by a run after the given one, when one is given), each left out unless it is still listed,
    and a project left out unless it is confirmed."""
    rows = ledger_rows(conn, start - MAX_BATCH_GAP, start, decided_after=decided_after)
    label = next((row.label for row in reversed(rows) if row.label is not None), None)
    if label is None:
        return None
    project_names = {
        p.id: choice for choice, p in projects.items() if p.status is ProjectStatus.CONFIRMED
    }
    type_names = {w.id: w.name for w in work_types}
    hint = Hint(
        NO_PROJECT if label.project_id is None else project_names.get(label.project_id),
        NO_WORK_TYPE if label.work_type_id is None else type_names.get(label.work_type_id),
    )
    return None if hint.project is None and hint.work_type is None else hint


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
    """Writes one model call's row and, unless the call failed for good, its log record naming
    the run and the call."""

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
        *,
        rejected: Sequence[str] = (),
        retried: bool = False,
        fails_windows: bool = False,
    ) -> int:
        """Record the call with its error, or with the windows its reply left unlabelled."""
        latency_ms = round((time.monotonic() - self._began) * 1000)
        call_id = record_call(
            self._conn,
            self._run_id,
            self._starts,
            self._prompt,
            reply,
            usage,
            tuple(rejected) if error is None else (f"{error}: {detail}" if detail else error,),
            latency_ms,
            self._now,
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
        if retried:
            log.info("model call asked again", extra=fields(**record))
        elif reply is not None:
            log.warning("model reply rejected", extra=fields(**record))
        elif fails_windows:
            log.warning("model call timed out", extra=fields(**record))
        return call_id


def _record(
    conn: sqlite3.Connection, report: RunReport, windows: Sequence[DecidedWindow], now: datetime
) -> None:
    if report.run_id is None:
        raise RuntimeError("windows recorded outside a run")
    relabelling = report.relabelling
    windows = [
        replace(
            window,
            missing_streams=relabelling[window.start]
            if window.start in relabelling
            else report.span.missing_streams(window.start),
        )
        for window in windows
    ]
    recorded = record_windows(
        conn, report.run_id, windows, now=now, replacing=report.taken_again.union(relabelling)
    )
    report.relabelled += sum(window.start in relabelling for window in recorded.written)
    report.blocks += recorded.blocks
    report.windows.update(window.outcome for window in recorded.written)
    report.without.update(
        stream for window in recorded.written for stream in window.missing_streams
    )
    record_run_totals(conn, report.run_id, report.totals)


def _notify_capped(host: Notifier, capped: Capped, cap: SpendCap) -> None:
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


def classification_batches(activities: Sequence[WindowActivity]) -> Iterator[list[WindowActivity]]:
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
        "relabelled": report.relabelled,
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
