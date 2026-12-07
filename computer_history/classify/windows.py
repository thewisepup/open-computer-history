from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import NamedTuple, TypeVar
from urllib.parse import urlsplit

from computer_history.classify.awake import awake_for
from computer_history.sources.activitywatch import (
    AFK_SOURCE,
    WEB_SOURCE,
    WINDOW_SOURCE,
    AfkSpan,
    stored_afk_spans,
)
from computer_history.sources.capture_spool import (
    CAPTURE_TOLERANCE,
    SCREENSHOT_SOURCE,
    SPOOL_STREAMS,
    WINDOW_TEXT_SOURCE,
    SpoolError,
    spool_backlog,
)
from computer_history.store import SignalSpan, first_observation_at, get_progress, signals_between
from computer_history.store.classification import (
    CLASSIFICATION_WINDOW,
    WindowOutcome,
    decided_window_starts,
    grid_floor,
)

STALLED_AFTER = timedelta(hours=2)
STARTUP_WAIT = timedelta(minutes=30)
HORIZON = timedelta(days=14)
SETTLED_STREAMS = (WINDOW_SOURCE, AFK_SOURCE, WEB_SOURCE)
MAX_TITLES_PER_APP = 8
MAX_URLS_PER_APP = 8
MAX_PATH_SEGMENTS = 4
MAX_SEGMENT_CHARS = 40
MIN_TOKEN_CHARS = 16
MIN_DIGITLESS_TOKEN_CHARS = 20
TOKEN_UPPER_SHARE = (0.25, 0.75)
UNNAMED_APP = "(no name)"
ELIDED = "…"
REDACTED_SEGMENT = "[id]"
WEB_SCHEMES = frozenset({"http", "https"})
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_RUN = re.compile(rf"[A-Za-z0-9_-]{{{MIN_TOKEN_CHARS},}}")
_ALNUM_RUN = re.compile(rf"[A-Za-z0-9]{{{MIN_TOKEN_CHARS},}}")
_HEX_RUN = re.compile(r"[0-9A-Fa-f-]+")

Interval = tuple[datetime, datetime]
Timed = TypeVar("Timed")


@dataclass(frozen=True)
class AppTime:
    """One app's attended time in a classification window, with its titles and URLs (domain and
    path) ranked by time."""

    app: str
    seconds: float
    titles: tuple[tuple[str, float], ...]
    urls: tuple[tuple[str, float], ...]


@dataclass(frozen=True)
class WindowActivity:
    """What one classification window holds, and its outcome when it needs no model call."""

    start: datetime
    attended_seconds: float
    afk_seconds: float
    unobserved_seconds: float
    apps: tuple[AppTime, ...]
    outcome: WindowOutcome | None
    afk_spans: tuple[Interval, ...]


class TextKind(Enum):
    WINDOW = "window"
    RECOGNIZED = "recognized"


@dataclass(frozen=True)
class CapturedText:
    """Text captured from an app the window attended, at an instant outside AFK time."""

    at: datetime
    app: str
    kind: TextKind
    text: str


@dataclass(frozen=True)
class BatchCaptures:
    """The text captured in a batch's windows, and how many captures were left out because their
    app was not in front."""

    by_window: Mapping[datetime, Sequence[CapturedText]]
    unmatched: int


@dataclass(frozen=True)
class SourceHealth:
    """Where the spool is, and what the running watchdog last judged of the sources and since when
    it has run without a break."""

    spool: Path
    agent_dead_since: datetime | None = None
    activitywatch_down: bool = False
    watching_since: datetime | None = None


@dataclass(frozen=True)
class SettledSpan:
    """The whole classification windows a run may take, and since when each missing stream has
    been missing."""

    start: datetime
    end: datetime
    missing_since: Mapping[str, datetime]

    def missing_streams(self, window: datetime) -> tuple[str, ...]:
        """The streams missing since before the window ends."""
        end = window + CLASSIFICATION_WINDOW
        return tuple(sorted(s for s, since in self.missing_since.items() if since < end))


class SettledStream(NamedTuple):
    """An ActivityWatch stream that has settled, how far, and when its ingest last moved."""

    stream: str
    until: datetime
    moved_at: datetime


def settled_streams(conn: sqlite3.Connection) -> list[SettledStream]:
    """The ActivityWatch streams that have settled any time."""
    return [
        SettledStream(stream, progress.settled_until, progress.advanced_at)
        for stream in SETTLED_STREAMS
        if (progress := get_progress(conn, stream)) is not None
        and progress.settled_until is not None
    ]


def settled_range(
    conn: sqlite3.Connection,
    now: datetime,
    health: SourceHealth,
    started: datetime | None,
    earliest: datetime,
) -> SettledSpan | None:
    """The whole windows every working stream has settled, from where history begins but no
    earlier than the window holding the earliest instant, with the missing streams in them, or
    None when ActivityWatch has settled nothing."""
    settled = settled_streams(conn)
    first = first_observation_at(conn, SETTLED_STREAMS)
    if not settled or first is None:
        return None
    missing_since: dict[str, datetime] = {}
    bounds = [now]
    for stream, until, moved_at in settled:
        if health.activitywatch_down and _stalled(conn, moved_at, now, started, health):
            _miss(missing_since, [stream], until)
        else:
            bounds.append(until)
    captured = {
        stream: progress.settled_until
        for stream in SPOOL_STREAMS
        if (progress := get_progress(conn, stream)) is not None
    }
    newest = max((at for at in captured.values() if at is not None), default=first)
    match _spool_state(conn, now, health):
        case _Spool.WAITING:
            bounds.append(newest)
        case _Spool.STALLED | _Spool.OPEN:
            _miss(missing_since, list(captured) or SPOOL_STREAMS, newest)
        case _Spool.EMPTY:
            pass
    if health.agent_dead_since is not None:
        _miss(missing_since, list(captured), health.agent_dead_since)
    start = max(grid_floor(first), grid_floor(earliest))
    end = grid_floor(min(bounds))
    return SettledSpan(start, end, missing_since) if start < end else None


def _stalled(
    conn: sqlite3.Connection,
    moved_at: datetime,
    now: datetime,
    started: datetime | None,
    health: SourceHealth,
) -> bool:
    """Whether a stream that last moved at the instant has stalled: two awake hours since, or
    silent through the first half hour after the newest start or wake."""
    if started is not None and moved_at < started and now - started >= STARTUP_WAIT:
        return True
    return _awake_two_hours(conn, moved_at, now, health)


def _awake_two_hours(
    conn: sqlite3.Connection, since: datetime, now: datetime, health: SourceHealth
) -> bool:
    since = max(since, now - HORIZON)
    return awake_for(conn, since, now, STALLED_AFTER, health.watching_since)


def _miss(missing_since: dict[str, datetime], streams: Iterable[str], since: datetime) -> None:
    for stream in streams:
        missing_since[stream] = min(since, missing_since.get(stream, since))


class _Spool(Enum):
    """Unstored records: none, only in the agent's open file, in finished files waiting, or in
    finished files waiting two awake hours or a spool that cannot be read."""

    EMPTY = "empty"
    OPEN = "open"
    WAITING = "waiting"
    STALLED = "stalled"


def _spool_state(conn: sqlite3.Connection, now: datetime, health: SourceHealth) -> _Spool:
    try:
        backlog = spool_backlog(health.spool)
    except SpoolError:
        return _Spool.STALLED
    if backlog.waiting:
        finished = backlog.oldest_finished_at
        stuck = finished is not None and _awake_two_hours(conn, finished, now, health)
        return _Spool.STALLED if stuck else _Spool.WAITING
    return _Spool.OPEN if backlog.unstored else _Spool.EMPTY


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
        signals_between(conn, (WINDOW_SOURCE, WEB_SOURCE, *SPOOL_STREAMS), start, end),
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
    captures = [s for s in signals if s.source in SPOOL_STREAMS and (s.app or s.title)]
    judged = _union([*afk, *active])
    vouched = [
        (c.started_at - CAPTURE_TOLERANCE, c.started_at + CAPTURE_TOLERANCE) for c in captures
    ]
    active = _union([*active, *_minus(_clip(vouched, start, end), judged)])
    focused = _union((s.started_at, s.ended_at) for s in signals if s.source == WINDOW_SOURCE)
    signals = [*signals, *_capture_focus(captures, focused)]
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
    return WindowActivity(start, attended, away, unobserved, apps, outcome, tuple(afk))


def captured_text(conn: sqlite3.Connection, activities: Sequence[WindowActivity]) -> BatchCaptures:
    """The window text and recognized text captured in each window, oldest first, keeping text
    from apps the window attended and dropping text captured while AFK."""
    if not activities:
        return BatchCaptures({}, 0)
    by_start = {activity.start: activity for activity in activities}
    start, end = min(by_start), max(by_start) + CLASSIFICATION_WINDOW
    kinds = {WINDOW_TEXT_SOURCE: TextKind.WINDOW, SCREENSHOT_SOURCE: TextKind.RECOGNIZED}
    found: dict[datetime, list[CapturedText]] = defaultdict(list)
    unmatched = 0
    for signal in signals_between(conn, tuple(kinds), start, end):
        activity = by_start.get(grid_floor(signal.started_at))
        if activity is None or not signal.text or not signal.app:
            continue
        if any(a <= signal.started_at < b for a, b in activity.afk_spans):
            continue
        named = signal.app.casefold()
        app = next((a.app for a in activity.apps if a.app.casefold() == named), None)
        if app is None:
            unmatched += 1
            continue
        found[activity.start].append(
            CapturedText(signal.started_at, app, kinds[signal.source], signal.text)
        )
    return BatchCaptures(found, unmatched)


def _short_url(url: str | None, domain: str | None) -> str | None:
    """A web page's address as its site and path, with no query or fragment, segments that look
    like tokens or ids redacted and a long path collapsed."""
    if not url:
        return domain
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return domain
    if parts.scheme.lower() not in WEB_SCHEMES or not host:
        return None
    segments = [_short_segment(s) for s in parts.path.split("/") if s]
    if len(segments) > MAX_PATH_SEGMENTS:
        segments = [*segments[: MAX_PATH_SEGMENTS - 2], ELIDED, segments[-1]]
    site = f"{host}:{port}" if port is not None and host in LOOPBACK_HOSTS else host
    return site + ("/" + "/".join(segments) if segments else "")


def _short_segment(segment: str) -> str:
    if _token_like(segment):
        return REDACTED_SEGMENT
    return segment if len(segment) <= MAX_SEGMENT_CHARS else segment[:MAX_SEGMENT_CHARS] + ELIDED


def _token_like(segment: str) -> bool:
    for run in _RUN.findall(segment):
        mixed_case = any(c.isupper() for c in run) and any(c.islower() for c in run)
        if any(c.isdigit() for c in run):
            if mixed_case or _HEX_RUN.fullmatch(run) or _ALNUM_RUN.search(run):
                return True
        elif len(run) >= MIN_DIGITLESS_TOKEN_CHARS and _random_case(run):
            return True
    return False


def _random_case(run: str) -> bool:
    letters = [c for c in run if c.isalpha()]
    share = sum(c.isupper() for c in letters) / len(letters)
    low, high = TOKEN_UPPER_SHARE
    return low <= share <= high


def _capture_focus(captures: Sequence[SignalSpan], focused: Sequence[Interval]) -> list[SignalSpan]:
    """Captures standing in for window focus where there is none, each focused from its capture
    until the next, at most the capture tolerance either side."""
    ordered = sorted(captures, key=lambda c: c.started_at)
    times = [c.started_at for c in ordered]
    focus: list[SignalSpan] = []
    floor = datetime.min.replace(tzinfo=UTC)
    for i, capture in enumerate(ordered):
        at = capture.started_at
        begin = max(at - CAPTURE_TOLERANCE, floor)
        floor = min([at + CAPTURE_TOLERANCE, *times[i + 1 : i + 2]])
        focus += [
            replace(capture, source=WINDOW_SOURCE, started_at=a, ended_at=b)
            for a, b in _minus([(begin, floor)], focused)
        ]
    return focus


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
    urls: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for signal in signals:
        if signal.source != WEB_SOURCE or not signal.title:
            continue
        shown = _short_url(signal.url, signal.domain)
        if not shown:
            continue
        tab = _clip([(signal.started_at, signal.ended_at)], start, end)
        for app, title, attended in titled:
            overlap = _seconds(_intersect(tab, attended)) if signal.title in title else 0
            if overlap:
                urls[app][shown] += overlap
    apps = [
        AppTime(
            app,
            _seconds(_union(intervals)),
            _ranked(titles[app], MAX_TITLES_PER_APP),
            _ranked(urls[app], MAX_URLS_PER_APP),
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
