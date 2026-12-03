from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from computer_history.classify import MAX_PROPOSALS_PER_RUN, MIN_CONFIDENCE
from computer_history.sources.activitywatch import WEB_SOURCE, WINDOW_SOURCE
from computer_history.sources.capture_spool import CAPTURE_TOLERANCE, RecordKind
from computer_history.store import (
    CLASSIFICATION_WINDOW,
    MAX_BLOCK_TAGS,
    WindowOutcome,
    grid_floor,
)
from computer_history.synthetic.afk import ReportedAfk
from computer_history.synthetic.answer_key import spelled, window_answer
from computer_history.synthetic.captures import Capture
from computer_history.synthetic.recordings import RecordedLabel
from computer_history.synthetic.runs import RunReason, scheduled_runs, work_types
from computer_history.synthetic.timeline import Timeline, observed_periods
from computer_history.text import match_key

Span = tuple[datetime, datetime]


@dataclass(frozen=True)
class OutcomeSpan:
    """Classification windows in a row with the same outcome."""

    start: datetime
    end: datetime
    outcome: WindowOutcome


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
    reason: RunReason
    capped: bool


@dataclass(frozen=True)
class Classification:
    """The work types, runs, window outcomes and blocks the dataset should end with."""

    work_types: tuple[str, ...]
    runs: tuple[ExpectedRun, ...]
    outcomes: tuple[OutcomeSpan, ...]
    blocks: tuple[ExpectedBlock, ...]
    replayed: int
    answered_from_key: int


def expected_classification(
    timeline: Timeline,
    afk: Sequence[ReportedAfk],
    records: Sequence[Capture],
    recorded: Mapping[datetime, RecordedLabel],
    *,
    replayed: int,
    answered_from_key: int,
) -> Classification:
    """Each window decided from what the sources report and labelled as its recorded reply says,
    else as the answer key does, the blocks those labels make, and the runs the faults call
    for."""
    projects = {match_key(s.project) for s in timeline.stretches if s.project is not None}
    projects.update(match_key(r.project) for r in recorded.values() if r.project is not None)
    if len(projects) > MAX_PROPOSALS_PER_RUN:
        raise ValueError(
            f"the timeline and recording name {len(projects)} projects, and the manifest cannot"
            f" tell which ones a run's cap of {MAX_PROPOSALS_PER_RUN} proposals refuses"
        )
    reported = _Reported(timeline, afk, records)
    offered = {work_type.name for work_type in work_types(timeline)}
    decided: list[tuple[datetime, WindowOutcome, ExpectedLabel | None]] = []
    for start in _window_starts(timeline, afk):
        outcome = reported.outcome(start)
        if outcome is not None:
            decided.append((start, outcome, None))
            continue
        reply = recorded.get(start)
        if reply is not None:
            decided.append((start, WindowOutcome.LABELLED, _replayed(reply, offered)))
            continue
        answer = window_answer(timeline.stretches, start)
        project = None
        if answer.project is not None and answer.confidence >= MIN_CONFIDENCE:
            project = match_key(spelled(answer.project, start))
        label = ExpectedLabel(
            project, answer.work_type, answer.confidence, answer.summary, answer.tags
        )
        decided.append((start, WindowOutcome.LABELLED, label))
    return Classification(
        work_types=tuple(work_type.name for work_type in work_types(timeline)),
        runs=tuple(ExpectedRun(r.at, r.reason, r.capped) for r in scheduled_runs(timeline)),
        outcomes=tuple(_outcome_spans(decided)),
        blocks=tuple(_blocks(decided)),
        replayed=replayed,
        answered_from_key=answered_from_key,
    )


def _replayed(reply: RecordedLabel, offered: set[str]) -> ExpectedLabel:
    """A recorded label as the store keeps it: Unassigned under the confidence floor, and no work
    type when it names one the user never added."""
    project = reply.project if reply.confidence >= MIN_CONFIDENCE else None
    return ExpectedLabel(
        None if project is None else match_key(project),
        reply.work_type if reply.work_type in offered else None,
        reply.confidence,
        reply.summary,
        reply.tags,
    )


class _Reported:
    """What the watchers and the capture agent report over the timeline, and each window's
    outcome from it."""

    def __init__(
        self, timeline: Timeline, afk: Sequence[ReportedAfk], records: Sequence[Capture]
    ) -> None:
        self._away = _Spans([(s.start, s.end) for s in afk if s.afk])
        self._present = _Spans([(s.start, s.end) for s in afk if not s.afk])
        periods = observed_periods(timeline, WINDOW_SOURCE)
        self._focus = _Spans([(s.start, s.end) for period in periods for s in period])
        self._captures = sorted(
            r.at for r in records if r.kind is RecordKind.CAPTURE and r.stretch is not None
        )

    def outcome(self, start: datetime) -> WindowOutcome | None:
        """A second implementation of the classifier's rule, on purpose: unobserved with no AFK
        verdict and no capture, AFK with nothing attended, empty with no app in front of the
        attended time, else None for a window to label."""
        end = start + CLASSIFICATION_WINDOW
        away = _union(self._away.within(start, end))
        present = _minus(_union(self._present.within(start, end)), away)
        first = bisect_left(self._captures, start)
        last = bisect_left(self._captures, end)
        vouched = [
            (max(at - CAPTURE_TOLERANCE, start), min(at + CAPTURE_TOLERANCE, end))
            for at in self._captures[first:last]
        ]
        attended = _union([*present, *_minus(vouched, _union([*away, *present]))])
        if not away and not attended:
            return WindowOutcome.UNOBSERVED
        if not attended:
            return WindowOutcome.AFK
        in_front = _union([*self._focus.within(start, end), *vouched])
        if not _intersect(in_front, attended):
            return WindowOutcome.EMPTY
        return None


class _Spans:
    """Spans in time order that do not overlap, found by the window they touch."""

    def __init__(self, spans: list[Span]) -> None:
        self._spans = spans
        self._starts = [start for start, _ in spans]
        self._ends = [end for _, end in spans]

    def within(self, start: datetime, end: datetime) -> list[Span]:
        first = bisect_right(self._ends, start)
        last = bisect_left(self._starts, end)
        return [(max(a, start), min(b, end)) for a, b in self._spans[first:last]]


def _union(spans: Sequence[Span]) -> list[Span]:
    merged: list[Span] = []
    for a, b in sorted(s for s in spans if s[0] < s[1]):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def _minus(spans: Sequence[Span], cuts: Sequence[Span]) -> list[Span]:
    left = [s for s in spans if s[0] < s[1]]
    for c, d in cuts:
        left = [p for a, b in left for p in ((a, min(b, c)), (max(a, d), b)) if p[0] < p[1]]
    return left


def _intersect(spans: Sequence[Span], others: Sequence[Span]) -> bool:
    return any(max(a, c) < min(b, d) for a, b in spans for c, d in others)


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


def _outcome_spans(
    decided: Sequence[tuple[datetime, WindowOutcome, ExpectedLabel | None]],
) -> Iterator[OutcomeSpan]:
    spans: list[OutcomeSpan] = []
    for start, outcome, _ in decided:
        end = start + CLASSIFICATION_WINDOW
        if spans and spans[-1].outcome is outcome and spans[-1].end == start:
            spans[-1] = OutcomeSpan(spans[-1].start, end, outcome)
        else:
            spans.append(OutcomeSpan(start, end, outcome))
    return iter(spans)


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
    """A second implementation of the store's block merge, on purpose, so the manifest does not
    trust the store's assembly."""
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
