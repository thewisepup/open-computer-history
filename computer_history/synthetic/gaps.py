from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from computer_history.sources.activitywatch import AFK_SOURCE, WINDOW_SOURCE
from computer_history.sources.capture_spool import CAPTURE_TOLERANCE, WINDOW_TEXT_SOURCE, RecordKind
from computer_history.store import Gap
from computer_history.synthetic.afk import ReportedAfk
from computer_history.synthetic.captures import Capture
from computer_history.synthetic.spans import Span, intersect, merge, outside
from computer_history.synthetic.timeline import FaultKind, Timeline, observed_periods

SHORTEST_GAP = timedelta(seconds=1)
EXPLAINED_KINDS = {FaultKind.PAUSED: RecordKind.PAUSED, FaultKind.EXCLUDED: RecordKind.EXCLUDED}


@dataclass(frozen=True)
class ExplainedGap:
    """A stretch with no captured text that a record explains: a pause, an excluded app or sleep."""

    start: datetime
    end: datetime
    kind: str


def unobserved(
    timeline: Timeline, afk: Sequence[ReportedAfk], records: Sequence[Capture]
) -> Mapping[str, tuple[Gap, ...]]:
    """Stretches of a second or more each source records nothing for, by source, counting captured
    text only while the user is present.
    """
    window = [(p[0].start, p[-1].end) for p in observed_periods(timeline, WINDOW_SOURCE)]
    present = merge((span.start, span.end) for span in afk if not span.afk)
    missed = _missed_by_agent(timeline, records, [start for start, _ in present])
    return {
        AFK_SOURCE: _gaps(outside([(s.start, s.end) for s in afk], timeline.start, timeline.end)),
        WINDOW_TEXT_SOURCE: _gaps(intersect(missed, present)),
        WINDOW_SOURCE: _gaps(outside(window, timeline.start, timeline.end)),
    }


def explained(
    timeline: Timeline, records: Sequence[Capture], afk: Sequence[ReportedAfk]
) -> tuple[ExplainedGap, ...]:
    """Each pause, excluded app's time in front and recorded sleep, oldest first."""
    starts = [start for start, _ in merge((s.start, s.end) for s in afk if not s.afk)]
    times = [record.at for record in records]
    faults = timeline.faults_of(*EXPLAINED_KINDS)
    gaps = [ExplainedGap(f.start, f.end, EXPLAINED_KINDS[f.kind].value) for f in faults]
    for record in records:
        if record.kind is RecordKind.SLEPT:
            end = _silent_until(timeline, record, times, starts)
            gaps.append(ExplainedGap(record.at, end, RecordKind.SLEPT.value))
    return tuple(sorted(gaps, key=lambda gap: (gap.start, gap.end)))


def _missed_by_agent(
    timeline: Timeline, records: Sequence[Capture], starts: Sequence[datetime]
) -> list[Span]:
    times = [record.at for record in records]
    missed: list[Span] = []
    for fault in timeline.faults_of(FaultKind.AGENT_DOWN, FaultKind.PERMISSION_LOST):
        before = bisect_right(times, fault.start) - 1
        after = bisect_left(times, fault.end)
        edge = timeline.start
        for index in range(max(before, 0), after + 1):
            if index > before:
                end = timeline.end if index == len(times) else times[index] - CAPTURE_TOLERANCE
                if edge < end:
                    missed.append((edge, end))
            if index < len(times):
                edge = _explained_until(timeline, records[index], times, starts)
    return missed


def _explained_until(
    timeline: Timeline, record: Capture, times: Sequence[datetime], starts: Sequence[datetime]
) -> datetime:
    tolerance = record.at + CAPTURE_TOLERANCE
    if record.kind not in (RecordKind.PAUSED, RecordKind.SLEPT):
        return tolerance
    return max(tolerance, _silent_until(timeline, record, times, starts))


def _silent_until(
    timeline: Timeline, record: Capture, times: Sequence[datetime], starts: Sequence[datetime]
) -> datetime:
    later = bisect_right(times, record.at)
    until = times[later] if later < len(times) else timeline.end
    awake = bisect_right(starts, record.at)
    if record.kind is RecordKind.SLEPT and awake < len(starts):
        until = min(until, starts[awake])
    return until


def _gaps(spans: Iterable[Span]) -> tuple[Gap, ...]:
    return tuple(Gap(start, end) for start, end in spans if end - start >= SHORTEST_GAP)
