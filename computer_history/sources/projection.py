from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from computer_history.logs import Fields, Outcome, fields
from computer_history.scrub import scrub_secrets
from computer_history.sources.activitywatch.adapter import ActivityWatch
from computer_history.sources.capture_spool.adapter import CaptureSpool
from computer_history.sources.contract import Projecting, StreamProjector
from computer_history.store import (
    Projector,
    RebuildAborted,
    RebuildResult,
    Signal,
    UnclaimedSource,
    projection_version,
    rebuild_signals,
)
from computer_history.text import strip_invisible

__all__ = [
    "KNOWN_SOURCES",
    "PROJECTION_VERSION",
    "ProjectionState",
    "projection_state",
    "projector_for",
    "reproject_signals",
]

KNOWN_SOURCES: tuple[type[Projecting], ...] = (ActivityWatch, CaptureSpool)
PROJECTION_VERSION = 1

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProjectionState:
    """The projection version stored signals were projected with, against this code's."""

    stored: int | None
    code: int

    @property
    def current(self) -> bool:
        return self.stored is None or self.stored >= self.code


def projection_state(conn: sqlite3.Connection) -> ProjectionState:
    """Whether stored signals were projected with this code's scrubber, which classification
    needs before any signal leaves the Mac.
    """
    return ProjectionState(projection_version(conn), PROJECTION_VERSION)


def projector_for(sources: Iterable[Projecting | type[Projecting]]) -> Projector:
    """One projector over every stream the sources claim, raising UnclaimedSource for any other.

    Two sources claiming one stream with different projectors are refused.
    """
    routes = _routes(sources)

    def project(source: str, payload: str) -> Signal | None:
        route = routes.get(source)
        if route is None:
            raise UnclaimedSource(source)
        signal = route(payload)
        return None if signal is None else _scrubbed(signal)

    return project


def _scrubbed(signal: Signal) -> Signal:
    """The signal without invisible characters, and with secrets in its title, URL and text
    replaced by typed markers.
    """
    return Signal(
        app=_visible(signal.app),
        domain=_visible(signal.domain),
        url=_scrub(signal.url),
        title=_scrub(signal.title),
        text=_scrub(signal.text),
        extras=signal.extras,
    )


def reproject_signals(
    conn: sqlite3.Connection,
    *,
    allow_shrink: bool = False,
    sources: Iterable[Projecting | type[Projecting]] = KNOWN_SOURCES,
    monotonic: Callable[[], float] = time.monotonic,
) -> RebuildResult:
    """Rebuild every signal from the stored observations through the known adapters' projectors."""
    sources = list(sources)
    log.info("rebuild started", extra=fields(allow_shrink=allow_shrink))
    began = monotonic()
    outcome, result, error = Outcome.CRASHED, None, None
    try:
        result = rebuild_signals(
            conn,
            projector_for(sources),
            claimed=_routes(sources).keys(),
            allow_shrink=allow_shrink,
            projection=PROJECTION_VERSION,
        )
        outcome = Outcome.OK
        return result
    except RebuildAborted as exc:
        outcome, error = Outcome.ABORTED, exc
        raise
    except sqlite3.Error as exc:
        outcome, error = Outcome.FAILED, exc
        raise
    except KeyboardInterrupt:
        outcome = Outcome.INTERRUPTED
        raise
    finally:
        record: Fields = {
            "outcome": outcome,
            "duration_ms": round((monotonic() - began) * 1000),
        }
        if result is not None:
            record.update(
                signals_before=result.signals_before,
                signals_after=result.signals_after,
                failed=result.skipped,
            )
        if isinstance(error, RebuildAborted):
            record.update(error=str(error), failed=error.failed, shrink=error.shrink)
        if outcome is Outcome.OK:
            log.info("rebuild finished", extra=fields(**record))
        else:
            log.error(
                "rebuild finished",
                extra=fields(**record),
                exc_info=error if outcome is Outcome.FAILED else None,
            )


def _visible(value: str | None) -> str | None:
    return None if value is None else strip_invisible(value) or None


def _scrub(value: str | None) -> str | None:
    return None if value is None else scrub_secrets(strip_invisible(value)) or None


def _routes(sources: Iterable[Projecting | type[Projecting]]) -> dict[str, StreamProjector]:
    routes: dict[str, StreamProjector] = {}
    for source in sources:
        for stream, project in source.projectors.items():
            if routes.setdefault(stream, project) != project:
                raise ValueError(f"stream {stream!r} is fed by more than one source")
    return routes
