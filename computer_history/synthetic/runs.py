from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from computer_history.classify import STALLED_AFTER
from computer_history.sources.activitywatch import (
    AFK_STABILITY_MARGIN_SECONDS,
    STABILITY_MARGIN_SECONDS,
)
from computer_history.store.classification import NewWorkType
from computer_history.synthetic.timeline import AFFECTED_STREAMS, Fault, FaultKind, Timeline

SETTLE_AFTER = timedelta(seconds=max(STABILITY_MARGIN_SECONDS, AFK_STABILITY_MARGIN_SECONDS) + 60)
STALLED_RUN_AFTER = STALLED_AFTER + timedelta(minutes=10)
WORK_TYPE_DEFINITIONS = {
    "coding": "writing, running or debugging code",
    "review": "reading someone else's code or pull requests",
    "comms": "chat and messages with other people",
    "writing": "drafting notes, docs or scripts",
    "meeting": "a call or video meeting",
    "research": "reading docs, articles or answers to learn something",
    "editing": "cutting and finishing video",
    "design": "making thumbnails and other images",
    "publishing": "uploading and scheduling what was made",
    "social": "reading and answering on social media",
}


class RunReason(Enum):
    STALLED = "activitywatch stalled"
    SPOOL_LATE = "spool read late"
    CAPPED = "spend capped"
    FINAL = "final"


@dataclass(frozen=True)
class ScheduledRun:
    """One classification run the dataset holds, and how far each source had been read by then."""

    at: datetime
    reason: RunReason
    activitywatch_read: datetime
    spool_read: datetime
    agent_dead_since: datetime | None = None
    capped: bool = False

    @property
    def activitywatch_down(self) -> bool:
        return self.activitywatch_read < self.at


def finished_at(timeline: Timeline) -> datetime:
    """When the build ingests the last of the timeline, once every source has settled it."""
    return timeline.end + SETTLE_AFTER


def scheduled_runs(timeline: Timeline) -> tuple[ScheduledRun, ...]:
    """The runs the faults call for, oldest first, then the final one."""
    moments = [
        (fault.start + STALLED_RUN_AFTER, RunReason.STALLED)
        for fault in _activitywatch_outages(timeline)
        if fault.end - fault.start > STALLED_RUN_AFTER
    ]
    moments += [(f.end, RunReason.SPOOL_LATE) for f in timeline.faults_of(FaultKind.SPOOL_UNREAD)]
    moments += [(f.start, RunReason.CAPPED) for f in timeline.faults_of(FaultKind.SPEND_CAPPED)]
    runs = [_run(timeline, at, reason) for at, reason in sorted(moments, key=lambda m: m[0])]
    now = finished_at(timeline)
    return (*runs, ScheduledRun(now, RunReason.FINAL, now, now))


def _run(timeline: Timeline, at: datetime, reason: RunReason) -> ScheduledRun:
    down = _holding(_activitywatch_outages(timeline), at)
    unread = [f for f in timeline.faults_of(FaultKind.SPOOL_UNREAD) if f.start < at <= f.end]
    dead = _holding(timeline.faults_of(FaultKind.AGENT_DOWN), at)
    capped = _holding(timeline.faults_of(FaultKind.SPEND_CAPPED), at, from_start=True)
    return ScheduledRun(
        at,
        reason,
        min((f.start for f in down), default=at),
        min((f.start for f in unread), default=at),
        min((f.start for f in dead), default=None),
        bool(capped),
    )


def _activitywatch_outages(timeline: Timeline) -> list[Fault]:
    """The faults that take all of ActivityWatch down, not one watcher."""
    every = set(AFFECTED_STREAMS[FaultKind.AW_DOWN])
    return [f for f in timeline.faults_of(FaultKind.AW_DOWN) if set(f.streams) == every]


def _holding(faults: list[Fault], at: datetime, *, from_start: bool = False) -> list[Fault]:
    return [f for f in faults if (f.start <= at if from_start else f.start < at) and at < f.end]


def work_types(timeline: Timeline) -> list[NewWorkType]:
    """The work types the user added before classification began: each one the timeline names."""
    names = sorted({s.work_type for s in timeline.stretches if s.work_type is not None})
    return [
        NewWorkType(name, WORK_TYPE_DEFINITIONS.get(name, f"time spent on {name}"))
        for name in names
    ]
