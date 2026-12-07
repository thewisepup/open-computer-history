from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, TypeAlias

from computer_history.classify import (
    API_KEY_SERVICES,
    Capped,
    FrontierState,
    NeedsYou,
    SourceHealth,
    Spend,
    SpendCap,
    WorkTypeNudge,
    api_key_set,
    classify_health_file,
    current_cap,
    frontier_state,
    needs_you,
    read_settings,
    spend,
    work_type_nudge,
)
from computer_history.host import Host, HostError
from computer_history.sources import (
    CaptureHealth,
    HealthFile,
    HealthUnreadable,
    IngestHealth,
    ProjectionState,
    capture_health,
    projection_state,
)
from computer_history.sources.activitywatch import AWApi
from computer_history.sources.capture_spool import (
    SCREENSHOT_SOURCE,
    WINDOW_TEXT_SOURCE,
    Coverage,
    ScreenshotHealth,
    agent_config_path,
    screenshot_health,
)
from computer_history.stable import (
    AgentStatus,
    BackupInventory,
    InstalledAgent,
    InstalledVersion,
    Layout,
    UnreadableAgentRecord,
    UpdateLogEntry,
    agent_statuses,
    backup_inventory,
    installed_agent,
    last_agent_fallback,
    last_update_log_entry,
    pointed,
)
from computer_history.store import (
    MIN_GAP_SECONDS,
    STATUS_WINDOW,
    Gap,
    OpenedStore,
    Profile,
    SourceCoverage,
    SourceSummary,
    StoreState,
    source_summary,
    status_reads,
)
from computer_history.store.classification import active_work_types
from computer_history.watchdog import (
    Assessment,
    Verdict,
    WatchdogFile,
    WatchdogState,
    assess,
    read_thresholds,
    recent_reopens,
    running_since,
    stopped,
)


class GapCause(Enum):
    ACTIVE = "while you were active"
    UNJUDGED = "cannot be judged: no aw-afk data"


@dataclass(frozen=True)
class CaptureGaps:
    """Window text's coverage gaps, judged from the capture agent's records against aw-afk."""

    coverage: Coverage | None
    gaps: tuple[tuple[Gap, GapCause], ...] = ()


@dataclass(frozen=True)
class JudgedElsewhere:
    source: str
    by: str


SourceGaps: TypeAlias = SourceCoverage | CaptureGaps | JudgedElsewhere


@dataclass(frozen=True)
class StoreDetails:
    sources: list[SourceSummary]
    gaps: list[SourceGaps]
    capture: CaptureHealth
    screenshots: ScreenshotHealth
    counts: dict[str, int]
    projection: ProjectionState


@dataclass(frozen=True)
class InstallDetails:
    current: InstalledVersion | None
    previous: InstalledVersion | None
    agent: InstalledAgent | None
    agent_fallback: UpdateLogEntry | None
    last_update: UpdateLogEntry | None
    update_log_error: str | None = None
    agent_record_error: str | None = None


@dataclass(frozen=True)
class SavedWatchdog:
    """The stable watchdog's saved state, its reopens in the last hour, and whether it stopped."""

    path: Path
    state: WatchdogState
    error: str | None = None
    reopens: tuple[datetime, ...] = ()
    stopped: bool = False


class ApiKeyState(Enum):
    SET = "set"
    UNSET = "unset"
    UNREADABLE = "unreadable"


@dataclass(frozen=True)
class ClassificationDetails:
    """What status shows about classification: its API key, what it spent against its spend cap,
    what was wrong in its config, its runs' failure streak, and from the store where it stands and
    how many work types are active (None when the store can't be read), with the nudge, and what
    it needs Brandon for."""

    keychain_service: str
    api_key: ApiKeyState
    cap: SpendCap
    spend: Spend | None = None
    capped: Capped | None = None
    api_key_error: str | None = None
    config_problems: tuple[str, ...] = ()
    work_types: int | None = None
    nudge: WorkTypeNudge | None = None
    frontier: FrontierState | None = None
    streak: IngestHealth | None = None
    streak_error: str | None = None
    needs_you: tuple[NeedsYou, ...] | None = None


@dataclass(frozen=True)
class StatusReport:
    assessment: Assessment
    store: StoreDetails | None
    classification: ClassificationDetails
    backups: BackupInventory
    backups_overdue: bool
    install: InstallDetails
    agents: list[AgentStatus] | None
    agents_error: str | None
    watchdog: SavedWatchdog


def status_report(
    store: OpenedStore,
    client: AWApi,
    host: Host,
    *,
    layout: Layout,
    stable_watchdog: WatchdogFile,
    spool: Path,
    profile: Profile,
    now: datetime,
    hostname: str,
    day_start: datetime,
) -> StatusReport:
    db_path = store.path
    conn = store.conn if store.state is StoreState.READY else None
    saved, saved_error = stable_watchdog.read()
    beside = WatchdogFile.beside(db_path)
    if beside.path.resolve() == stable_watchdog.path.resolve():
        previous = saved
    else:
        previous, _ = beside.read()
    running = running_since(previous, now)
    assessment = assess(
        conn,
        client,
        spool=spool,
        health=HealthFile.beside(db_path),
        silent_after=read_thresholds(agent_config_path(db_path)).silent_after,
        watched_since=now - STATUS_WINDOW if running is None else running,
        unreachable_since=previous.unreachable_since,
        now=now,
        hostname=hostname,
    )
    details = None
    if conn is not None:
        details = _store_details(conn, client, assessment.buckets, spool, now, hostname, day_start)
    backups = backup_inventory(db_path)
    agents, agents_error = _agents(host, layout)
    return StatusReport(
        assessment=assessment,
        store=details,
        classification=_classification(
            host, profile, db_path, conn, now, _source_health(assessment, spool)
        ),
        backups=backups,
        backups_overdue=backups.overdue(now),
        install=_install(layout),
        agents=agents,
        agents_error=agents_error,
        watchdog=_saved_watchdog(stable_watchdog.path, saved, saved_error, now),
    )


def _source_health(assessment: Assessment, spool: Path) -> SourceHealth:
    agent, activitywatch = assessment.capture_agent, assessment.activitywatch
    return SourceHealth(
        spool,
        agent_dead_since=agent.last_seen if agent.verdict is Verdict.PROBLEM else None,
        activitywatch_down=activitywatch.verdict is Verdict.PROBLEM,
    )


def _classification(
    host: Host,
    profile: Profile,
    db_path: Path,
    conn: sqlite3.Connection | None,
    now: datetime,
    health: SourceHealth,
) -> ClassificationDetails:
    service = API_KEY_SERVICES[profile]
    settings = read_settings(agent_config_path(db_path))
    try:
        key = ApiKeyState.SET if api_key_set(host, profile) else ApiKeyState.UNSET
        error = None
    except HostError as exc:
        key, error = ApiKeyState.UNREADABLE, str(exc)
    try:
        streak, streak_error = classify_health_file(db_path).read(), None
    except HealthUnreadable as exc:
        streak, streak_error = None, str(exc)
    if conn is None:
        return ClassificationDetails(
            service,
            key,
            settings.cap,
            api_key_error=error,
            config_problems=settings.problems,
            streak=streak,
            streak_error=streak_error,
        )
    active = len(active_work_types(conn))
    return ClassificationDetails(
        service,
        key,
        settings.cap,
        spend(conn, now),
        current_cap(conn, settings.cap, now),
        error,
        settings.problems,
        active,
        work_type_nudge(conn, now=now),
        frontier_state(conn, now, health, settings.horizon, settings.cap),
        streak,
        streak_error,
        needs_you(conn, db_path, profile, now=now, horizon=settings.horizon, cap=settings.cap),
    )


def _store_details(
    conn: sqlite3.Connection,
    client: AWApi,
    buckets: Mapping[str, Any] | None,
    spool: Path,
    now: datetime,
    hostname: str,
    day_start: datetime,
) -> StoreDetails:
    summaries = source_summary(conn)
    capture = capture_health(
        conn,
        summaries,
        spool,
        client,
        buckets,
        now=now,
        window=STATUS_WINDOW,
        hostname=hostname,
        min_gap_seconds=MIN_GAP_SECONDS,
        day_start=day_start,
    )
    skip = {SCREENSHOT_SOURCE, WINDOW_TEXT_SOURCE} if capture.reported else {SCREENSHOT_SOURCE}
    coverage, counts = status_reads(conn, summaries, skip=skip)
    return StoreDetails(
        summaries,
        _gaps(summaries, coverage, capture),
        capture,
        screenshot_health(conn, day_start=day_start, now=now),
        counts,
        projection_state(conn),
    )


def _gaps(
    summaries: list[SourceSummary], coverage: list[SourceCoverage], capture: CaptureHealth
) -> list[SourceGaps]:
    by_source = {checked.summary.source: checked for checked in coverage}
    found: list[SourceGaps] = []
    for summary in summaries:
        if summary.source in by_source:
            found.append(by_source[summary.source])
        elif summary.source == WINDOW_TEXT_SOURCE:
            found.append(_capture_gaps(capture.coverage))
        elif summary.source == SCREENSHOT_SOURCE and capture.coverage is not None:
            found.append(JudgedElsewhere(SCREENSHOT_SOURCE, WINDOW_TEXT_SOURCE))
    return found


def _capture_gaps(coverage: Coverage | None) -> CaptureGaps:
    if coverage is None:
        return CaptureGaps(None)
    gaps = [(gap, GapCause.ACTIVE) for gap in coverage.unobserved]
    gaps += [(gap, GapCause.UNJUDGED) for gap in coverage.unjudged]
    return CaptureGaps(coverage, tuple(sorted(gaps, key=lambda found: (found[0], found[1].value))))


def _install(layout: Layout) -> InstallDetails:
    try:
        fallback = last_agent_fallback(layout.update_log)
    except (OSError, ValueError):
        fallback = None
    try:
        last, error = last_update_log_entry(layout.update_log), None
    except (OSError, ValueError) as exc:
        last, error = None, str(exc)
    agent, record_error = installed_agent(layout), None
    if isinstance(agent, UnreadableAgentRecord):
        agent, record_error = None, agent.error
    return InstallDetails(
        pointed(layout.current),
        pointed(layout.previous),
        agent,
        fallback,
        last,
        error,
        record_error,
    )


def _agents(host: Host, layout: Layout) -> tuple[list[AgentStatus] | None, str | None]:
    try:
        return agent_statuses(host, layout), None
    except HostError as exc:
        return None, str(exc)


def _saved_watchdog(
    path: Path, state: WatchdogState, error: str | None, now: datetime
) -> SavedWatchdog:
    if error is not None or state.ran_at is None:
        return SavedWatchdog(path, state, error)
    reopens = recent_reopens(state.reopened, now)
    return SavedWatchdog(path, state, None, reopens, stopped(state, now))
