from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TypeVar

from computer_history.sources.activitywatch import (
    AFK_SOURCE,
    WEB_SOURCE,
    WINDOW_SOURCE,
    AfkSpan,
    stored_afk_spans,
)
from computer_history.store import (
    CLASSIFICATION_WINDOW,
    SignalSpan,
    WindowOutcome,
    decided_window_starts,
    first_observation_at,
    get_progress,
    signals_between,
)

HORIZON = timedelta(days=14)
SETTLED_STREAMS = (WINDOW_SOURCE, AFK_SOURCE, WEB_SOURCE)
MAX_TITLES_PER_APP = 8
MAX_DOMAINS_PER_APP = 8
UNNAMED_APP = "(no name)"

Interval = tuple[datetime, datetime]
Timed = TypeVar("Timed")


@dataclass(frozen=True)
class AppTime:
    """One app's attended time in a classification window, with its titles and domains ranked by
    time."""

    app: str
    seconds: float
    titles: tuple[tuple[str, float], ...]
    domains: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class WindowActivity:
    """What one classification window holds, and its outcome when it needs no model call."""

    start: datetime
    attended_seconds: float
    afk_seconds: float
    unobserved_seconds: float
    apps: tuple[AppTime, ...]
    outcome: WindowOutcome | None


def grid_floor(at: datetime) -> datetime:
    """The start of the classification window holding the instant."""
    at = at.astimezone(UTC)
    return at.replace(minute=at.minute - at.minute % 5, second=0, microsecond=0)


def settled_range(conn: sqlite3.Connection, now: datetime) -> Interval | None:
    """The span of whole classification windows ActivityWatch has settled, from where its history
    begins but no earlier than the horizon, or None when nothing has settled."""
    settled = [
        progress.settled_until
        for stream in SETTLED_STREAMS
        if (progress := get_progress(conn, stream)) is not None
        and progress.settled_until is not None
    ]
    first = first_observation_at(conn, SETTLED_STREAMS)
    if not settled or first is None:
        return None
    start = max(grid_floor(first), grid_floor(now - HORIZON))
    end = grid_floor(min(*settled, now))
    return (start, end) if start < end else None


def pending_windows(conn: sqlite3.Connection, start: datetime, end: datetime) -> list[datetime]:
    """The classification windows in the span with no ledger row yet, oldest first."""
    decided = decided_window_starts(conn, start, end)
    starts: list[datetime] = []
    at = start
    while at < end:
        if at not in decided:
            starts.append(at)
        at += CLASSIFICATION_WINDOW
    return starts


def observe_windows(conn: sqlite3.Connection, starts: Sequence[datetime]) -> list[WindowActivity]:
    """What each of the classification windows holds, read from stored AFK spans and signals."""
    if not starts:
        return []
    start, end = min(starts), max(starts) + CLASSIFICATION_WINDOW
    afk = _by_window(stored_afk_spans(conn, start, end), lambda span: (span.start, span.end))
    signals = _by_window(
        signals_between(conn, (WINDOW_SOURCE, WEB_SOURCE), start, end),
        lambda span: (span.started_at, span.ended_at),
    )
    return [_activity(window, afk.get(window, []), signals.get(window, [])) for window in starts]


def _by_window(
    items: Iterable[Timed], times: Callable[[Timed], Interval]
) -> dict[datetime, list[Timed]]:
    found: dict[datetime, list[Timed]] = defaultdict(list)
    for item in items:
        begin, finish = times(item)
        window = grid_floor(begin)
        while window < finish or window == begin:
            found[window].append(item)
            window += CLASSIFICATION_WINDOW
    return found


def _activity(
    start: datetime, afk_spans: Sequence[AfkSpan], signals: Sequence[SignalSpan]
) -> WindowActivity:
    end = start + CLASSIFICATION_WINDOW
    afk = _union(_clip([(s.start, s.end) for s in afk_spans if s.afk], start, end))
    active = _minus(
        _union(_clip([(s.start, s.end) for s in afk_spans if not s.afk], start, end)), afk
    )
    attended, away = _seconds(active), _seconds(afk)
    unobserved = (end - start).total_seconds() - attended - away
    apps = _app_times(start, end, active, signals)
    outcome = None
    if not afk and not active:
        outcome = WindowOutcome.UNOBSERVED
    elif not active:
        outcome = WindowOutcome.AFK
    elif not apps:
        outcome = WindowOutcome.EMPTY
    return WindowActivity(start, attended, away, unobserved, apps, outcome)


def _app_times(
    start: datetime, end: datetime, active: Sequence[Interval], signals: Sequence[SignalSpan]
) -> tuple[AppTime, ...]:
    focus: dict[str, list[Interval]] = defaultdict(list)
    titles: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    titled: list[tuple[str, str, list[Interval]]] = []
    for signal in signals:
        if signal.source != WINDOW_SOURCE:
            continue
        attended = _intersect(_clip([(signal.started_at, signal.ended_at)], start, end), active)
        app = signal.app or UNNAMED_APP
        focus[app] += attended
        if signal.title and attended:
            titles[app][signal.title] += _seconds(attended)
            titled.append((app, signal.title, attended))
    domains: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for signal in signals:
        if signal.source != WEB_SOURCE or not signal.domain or not signal.title:
            continue
        tab = _clip([(signal.started_at, signal.ended_at)], start, end)
        for app, title, attended in titled:
            overlap = _seconds(_intersect(tab, attended)) if signal.title in title else 0
            if overlap:
                domains[app][signal.domain] += overlap
    apps = [
        AppTime(
            app,
            _seconds(_union(intervals)),
            _ranked(titles[app], MAX_TITLES_PER_APP),
            _ranked(domains[app], MAX_DOMAINS_PER_APP),
        )
        for app, intervals in focus.items()
    ]
    return tuple(sorted((a for a in apps if a.seconds > 0), key=lambda a: (-a.seconds, a.app)))


def _ranked(seconds: dict[str, float], limit: int) -> tuple[tuple[str, float], ...]:
    return tuple(sorted(seconds.items(), key=lambda item: (-item[1], item[0]))[:limit])


def _clip(spans: Iterable[Interval], start: datetime, end: datetime) -> list[Interval]:
    return [(max(a, start), min(b, end)) for a, b in spans if a < end and b > start]


def _union(spans: Iterable[Interval]) -> list[Interval]:
    merged: list[Interval] = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


def _intersect(spans: Sequence[Interval], others: Sequence[Interval]) -> list[Interval]:
    return [(max(a, c), min(b, d)) for a, b in spans for c, d in others if max(a, c) < min(b, d)]


def _minus(spans: Sequence[Interval], cuts: Sequence[Interval]) -> list[Interval]:
    left = list(spans)
    for c, d in cuts:
        left = [
            piece
            for a, b in left
            for piece in ((a, min(b, c)), (max(a, d), b))
            if piece[0] < piece[1]
        ]
    return left


def _seconds(spans: Iterable[Interval]) -> float:
    return sum((b - a).total_seconds() for a, b in spans)
