from __future__ import annotations

import statistics
from collections import Counter
from dataclasses import dataclass

from computer_history.model_eval.review.session import Answer, AuditMark, ReviewSession

MAX_MISSED_PLANTS = 1
MAX_RESHOW_DISAGREEMENT = 0.10
TIMED_WINDOWS = 20


@dataclass(frozen=True)
class Progress:
    """How far through its windows a queue is, and the time left at the recent pace."""

    done: int
    total: int
    unsure: int
    seconds_per_window: float | None

    def seconds_left(self) -> float | None:
        if self.seconds_per_window is None:
            return None
        return self.seconds_per_window * (self.total - self.done)


@dataclass(frozen=True)
class PlantedCatches:
    """The planted wrong labels one sitting accepted windows over, how many it caught, and the
    positions its accepted windows span."""

    session: str
    planted: int
    caught: int
    first: int
    last: int

    def recheck(self) -> bool:
        return self.planted - self.caught > MAX_MISSED_PLANTS


@dataclass(frozen=True)
class ReshowAgreement:
    """How many re-shown windows were labelled again, and how many got a different label."""

    labelled: int
    disagreed: int

    def fuzzy(self) -> bool:
        return self.labelled > 0 and self.disagreed / self.labelled > MAX_RESHOW_DISAGREEMENT


@dataclass(frozen=True)
class ReviewReport:
    progress: Progress
    planted: tuple[PlantedCatches, ...]
    reshows: ReshowAgreement
    marks: dict[AuditMark, int]
    picks: dict[str, int]


def review_report(session: ReviewSession) -> ReviewReport:
    """The queue's progress, each sitting's planted checks, the re-shown windows' agreement,
    and the tally of audit marks and finalist picks."""
    accepted = {i: a for i, a in session.answers.items() if a.accepted}
    return ReviewReport(
        progress=_progress(session, accepted),
        planted=_planted(session, accepted),
        reshows=_reshows(session, accepted),
        marks=dict(Counter(a.mark for a in accepted.values() if a.mark is not None)),
        picks=dict(Counter(a.pick for a in accepted.values() if a.pick is not None)),
    )


def _progress(session: ReviewSession, accepted: dict[int, Answer]) -> Progress:
    done = sum(index in accepted for index in session.order)
    recent = sorted((a for a in accepted.values() if a.at), key=lambda a: a.at or 0)
    timed = [a.seconds for a in recent[-TIMED_WINDOWS:] if a.seconds > 0]
    return Progress(
        done=done,
        total=len(session.order),
        unsure=sum(a.unsure for a in accepted.values()),
        seconds_per_window=statistics.median(timed) if timed else None,
    )


def _planted(session: ReviewSession, accepted: dict[int, Answer]) -> tuple[PlantedCatches, ...]:
    positions = {index: position for position, index in enumerate(session.order)}
    sittings: dict[str, list[int]] = {}
    for index, answer in accepted.items():
        sittings.setdefault(answer.session, []).append(index)
    found: list[PlantedCatches] = []
    for sitting, indexes in sorted(sittings.items()):
        planted = [i for i in indexes if session.items[i].planted]
        caught = [i for i in planted if _label(accepted[i]) != _shown(session, i)]
        spans = [positions[i] + 1 for i in indexes if i in positions]
        found.append(PlantedCatches(sitting, len(planted), len(caught), min(spans), max(spans)))
    return tuple(found)


def _reshows(session: ReviewSession, accepted: dict[int, Answer]) -> ReshowAgreement:
    pairs = [
        (answer, accepted[original])
        for index, answer in accepted.items()
        if (original := session.items[index].reshow_of) is not None and original in accepted
    ]
    return ReshowAgreement(len(pairs), sum(_label(a) != _label(b) for a, b in pairs))


def _label(answer: Answer) -> tuple[str | None, str | None]:
    return answer.project, answer.work_type


def _shown(session: ReviewSession, index: int) -> tuple[str | None, str | None]:
    shown = session.items[index].shown
    return shown.project, shown.work_type
