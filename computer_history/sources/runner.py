from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import NoReturn

from computer_history.sources.commit import (
    FailureKind,
    StrayObservation,
    StreamFailure,
    commit_pull,
    failure_of,
)
from computer_history.sources.contract import Source
from computer_history.sources.projection import projector_for
from computer_history.store import Projector, SpoolHold, UnclaimedSource, get_progress

__all__ = [
    "POLL_INTERVAL_SECONDS",
    "CycleSummary",
    "IngestOutcome",
    "poll",
    "watch",
]

POLL_INTERVAL_SECONDS = 60

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class IngestOutcome:
    """What one poll wrote for a stream: every observation before settled_until is now stored.

    rejected counts the records the source could not use and skipped.
    """

    inserted: int
    skipped: int
    held_back: int
    settled_until: datetime | None
    rejected: int = 0


@dataclass(frozen=True)
class CycleSummary:
    """One poll's outcomes for the streams that committed, and the failures that cut it short."""

    at: datetime
    outcomes: dict[str, IngestOutcome] = field(default_factory=dict[str, IngestOutcome])
    failures: tuple[StreamFailure, ...] = ()
    duration_s: float = field(default=0.0, compare=False)

    @property
    def ok(self) -> bool:
        return not self.failures


def poll(
    conn: sqlite3.Connection,
    sources: Sequence[Source],
    *,
    now: datetime | None = None,
    monotonic: Callable[[], float] = time.monotonic,
) -> CycleSummary:
    """Poll every stream of every source once, one commit per pull. A failing source skips only its
    own streams, and a busy database ends the cycle.
    """
    began = monotonic()
    at = datetime.now(UTC) if now is None else now
    project = projector_for(sources)
    outcomes: dict[str, IngestOutcome] = {}
    failures: list[StreamFailure] = []
    seen: set[str] = set()
    for source in sources:
        stream = None
        try:
            streams = list(source.streams())
            _claim(seen, streams)
            for stream in streams:
                try:
                    _poll_stream(conn, source, stream, project, outcomes, now=at)
                except (UnclaimedSource, StrayObservation) as exc:
                    failures.append(failure_of(stream, exc))
        except _DuplicateStream:
            raise
        except Exception as exc:
            failure = failure_of(stream, exc)
            if failure.kind is FailureKind.DATABASE:
                raise
            failures.append(failure)
            if failure.kind is FailureKind.DATABASE_BUSY:
                break
    return CycleSummary(at, outcomes, tuple(failures), monotonic() - began)


class _DuplicateStream(ValueError):
    pass


def _claim(seen: set[str], streams: list[str]) -> None:
    for stream in streams:
        if stream in seen:
            raise _DuplicateStream(f"stream {stream!r} is fed by more than one source")
        seen.add(stream)


def _poll_stream(
    conn: sqlite3.Connection,
    source: Source,
    stream: str,
    project: Projector,
    outcomes: dict[str, IngestOutcome],
    *,
    now: datetime,
) -> None:
    so_far = IngestOutcome(0, 0, 0, None)
    more = True
    while more:
        progress = get_progress(conn, stream)
        position = None if progress is None else progress.position
        pulled = source.pull_after(stream, position, now=now)
        written = commit_pull(conn, stream, pulled, project=project, now=now, progress_from=pulled)
        so_far = outcomes[stream] = IngestOutcome(
            so_far.inserted + written.inserted,
            so_far.skipped + written.skipped,
            so_far.held_back + pulled.held_back,
            pulled.settled_until or so_far.settled_until,
            so_far.rejected + pulled.rejected,
        )
        more = pulled.more


def watch(
    conn: sqlite3.Connection,
    sources: Sequence[Source],
    *,
    report: Callable[[CycleSummary, float], None],
    interval: float = POLL_INTERVAL_SECONDS,
    clock: Callable[[], datetime] | None = None,
    monotonic: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
    hold: SpoolHold | None = None,
) -> NoReturn:
    """Poll forever, reporting each cycle and the seconds until the next one.

    After an ok cycle it releases an active spool hold.
    """
    clock = clock or (lambda: datetime.now(UTC))
    monotonic = monotonic or time.monotonic
    sleep = sleep or time.sleep
    while True:
        summary = poll(conn, sources, now=clock(), monotonic=monotonic)
        if hold is not None and summary.ok and hold.active:
            hold.release()
            log.info("a cycle completed: spool files are deleted again once stored")
        delay = max(0.0, interval - summary.duration_s)
        report(summary, delay)
        sleep(delay)
