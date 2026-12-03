from __future__ import annotations

from collections import Counter
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import datetime

from computer_history.classify.labels import MIN_CONFIDENCE
from computer_history.classify.windows import window_activities
from computer_history.sources.activitywatch import WEB_SOURCE, WINDOW_SOURCE, AfkSpan
from computer_history.sources.capture_spool import (
    SCREENSHOT_SOURCE,
    WINDOW_TEXT_SOURCE,
    RecordKind,
)
from computer_history.store import (
    CLASSIFICATION_WINDOW,
    MAX_BLOCK_TAGS,
    SignalSpan,
    WindowOutcome,
    grid_floor,
)
from computer_history.synthetic.afk import ReportedAfk
from computer_history.synthetic.answer_key import spelled, window_answer
from computer_history.synthetic.captures import Capture
from computer_history.synthetic.runs import scheduled_runs, work_types
from computer_history.synthetic.screenshots import agent_screenshots
from computer_history.synthetic.timeline import Timeline, observed_periods
from computer_history.text import match_key


@dataclass(frozen=True)
class OutcomeSpan:
    """Classification windows in a row with the same outcome."""

    start: datetime
    end: datetime
    outcome: str


@dataclass(frozen=True)
class ExpectedLabel:
    """A labelled window's project (by match key, None for Unassigned) and work type."""

    project: str | None
    work_type: str | None
    confidence: float
    summary: str
    tags: tuple[str, ...]


@dataclass(frozen=True)
class ExpectedBlock:
    start: datetime
    end: datetime
    project: str | None
    work_type: str | None
    confidence: float
    summary: str
    tags: tuple[str, ...]


@dataclass(frozen=True)
class ExpectedRun:
    at: datetime
    reason: str
    capped: bool


@dataclass(frozen=True)
class Classification:
    """What classification holds once every run is done: the work types, the runs, each
    window's outcome from where history begins, and the blocks; and how many windows the answer
    key labelled in the build."""

    work_types: tuple[str, ...]
    runs: tuple[ExpectedRun, ...]
    outcomes: tuple[OutcomeSpan, ...]
    blocks: tuple[ExpectedBlock, ...]
    answered_from_key: int


def expected_classification(
    timeline: Timeline,
    afk: Sequence[ReportedAfk],
    records: Sequence[Capture],
    answered_from_key: int,
) -> Classification:
    """Each window decided from what the sources report and labelled as the answer key does,
    the blocks those labels make, and the runs the faults call for."""
    starts = _window_starts(timeline, afk)
    signals = [*_focus(timeline), *_captures(records)]
    spans = [AfkSpan(span.start, span.end, span.afk) for span in afk]
    decided: list[tuple[datetime, WindowOutcome, ExpectedLabel | None]] = []
    for activity in window_activities(starts, spans, signals):
        if activity.outcome is not None:
            decided.append((activity.start, activity.outcome, None))
            continue
        answer = window_answer(timeline.stretches, activity.start)
        project = None
        if answer.project is not None and answer.confidence >= MIN_CONFIDENCE:
            project = match_key(spelled(answer.project, activity.start))
        label = ExpectedLabel(
            project, answer.work_type, answer.confidence, answer.summary, answer.tags
        )
        decided.append((activity.start, WindowOutcome.LABELLED, label))
    return Classification(
        work_types=tuple(work_type.name for work_type in work_types(timeline)),
        runs=tuple(
            ExpectedRun(run.at, run.reason.value, run.capped) for run in scheduled_runs(timeline)
        ),
        outcomes=tuple(_outcome_spans(decided)),
        blocks=tuple(_blocks(decided)),
        answered_from_key=answered_from_key,
    )


def _window_starts(timeline: Timeline, afk: Sequence[ReportedAfk]) -> list[datetime]:
    """The windows from the one holding the first ActivityWatch observation to the range end."""
    firsts = [span.start for span in afk[:1]]
    for stream in (WINDOW_SOURCE, WEB_SOURCE):
        period = next(observed_periods(timeline, stream), None)
        if period:
            firsts.append(period[0].start)
    if not firsts:
        return []
    at, starts = grid_floor(min(firsts)), list[datetime]()
    while at < timeline.end:
        starts.append(at)
        at += CLASSIFICATION_WINDOW
    return starts


def _focus(timeline: Timeline) -> Iterator[SignalSpan]:
    for period in observed_periods(timeline, WINDOW_SOURCE):
        for s in period:
            yield SignalSpan(WINDOW_SOURCE, s.start, s.end, s.app, None, None, s.title, None)


def _captures(records: Sequence[Capture]) -> Iterator[SignalSpan]:
    captures = [r for r in records if r.kind is RecordKind.CAPTURE and r.stretch is not None]
    shots = [(shot.capture, SCREENSHOT_SOURCE) for shot in agent_screenshots(list(records))]
    for capture, source in [*((c, WINDOW_TEXT_SOURCE) for c in captures), *shots]:
        stretch = capture.stretch
        if stretch is not None:
            yield SignalSpan(
                source, capture.at, capture.at, stretch.app, None, None, stretch.title, None
            )


def _outcome_spans(
    decided: Sequence[tuple[datetime, WindowOutcome, ExpectedLabel | None]],
) -> Iterator[OutcomeSpan]:
    run: list[datetime] = []
    outcome: WindowOutcome | None = None
    for start, found, _ in decided:
        if run and found is not outcome:
            yield OutcomeSpan(run[0], run[-1] + CLASSIFICATION_WINDOW, _value(outcome))
            run = []
        run.append(start)
        outcome = found
    if run:
        yield OutcomeSpan(run[0], run[-1] + CLASSIFICATION_WINDOW, _value(outcome))


def _value(outcome: WindowOutcome | None) -> str:
    if outcome is None:
        raise ValueError("a run of windows with no outcome")
    return outcome.value


def _blocks(
    decided: Sequence[tuple[datetime, WindowOutcome, ExpectedLabel | None]],
) -> Iterator[ExpectedBlock]:
    """Labelled windows in a row with the same project and work type, one block each."""
    run: list[tuple[datetime, ExpectedLabel]] = []
    for start, _, label in decided:
        if label is None:
            yield from _block(run)
            run = []
            continue
        previous = run[-1][1] if run else None
        if previous is not None and (previous.project, previous.work_type) != (
            label.project,
            label.work_type,
        ):
            yield from _block(run)
            run = []
        run.append((start, label))
    yield from _block(run)


def _block(run: Sequence[tuple[datetime, ExpectedLabel]]) -> Iterator[ExpectedBlock]:
    if not run:
        return
    labels = [label for _, label in run]
    best = max(enumerate(labels), key=lambda pair: (pair[1].confidence, -pair[0]))[1]
    counts = Counter(tag for label in labels for tag in label.tags)
    order: dict[str, int] = {}
    for label in labels:
        for tag in label.tags:
            order.setdefault(tag, len(order))
    tags = sorted(counts, key=lambda tag: (-counts[tag], order[tag]))[:MAX_BLOCK_TAGS]
    yield ExpectedBlock(
        run[0][0],
        run[-1][0] + CLASSIFICATION_WINDOW,
        labels[0].project,
        labels[0].work_type,
        sum(label.confidence for label in labels) / len(labels),
        best.summary,
        tuple(tags),
    )
