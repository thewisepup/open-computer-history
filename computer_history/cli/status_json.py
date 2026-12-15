from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import fields, is_dataclass
from datetime import UTC, date, datetime
from enum import Enum
from pathlib import Path
from typing import TypeAlias, cast

from computer_history.cli.formatting import db_bytes
from computer_history.sources import CaptureHealth, ProjectionState, ingest_health_file
from computer_history.sources.activitywatch import AFK_SOURCE
from computer_history.sources.capture_spool import WINDOW_TEXT_SOURCE
from computer_history.stable import AgentStatus, BackupInventory, KeptBackup
from computer_history.status import (
    CaptureGaps,
    InstallDetails,
    JudgedElsewhere,
    SavedWatchdog,
    StatusReport,
    StoreDetails,
)
from computer_history.store import (
    MIN_GAP_SECONDS,
    STATUS_WINDOW,
    Gap,
    OpenedStore,
    Profile,
    SourceSummary,
    StoreState,
)
from computer_history.watchdog import REOPEN_LIMIT, Check, Finding, Reason

JSONValue: TypeAlias = None | bool | int | float | str | list["JSONValue"] | dict[str, "JSONValue"]
JSONObject: TypeAlias = dict[str, JSONValue]

UNOBSERVED = "unobserved"


def status_document(
    store: OpenedStore,
    report: StatusReport,
    *,
    aw_url: str,
    spool: Path,
    profile: Profile,
    now: datetime,
) -> JSONObject:
    """The status report as one JSON object, with UTC ISO times and raw counts and sizes."""
    assessment = report.assessment
    details = report.store
    return {
        "generated_at": _iso(now),
        "database": _database(store),
        "activitywatch": {
            "url": aw_url,
            "reachable": assessment.activitywatch.reason is not Reason.UNREACHABLE,
            "sources": _plain(assessment.aw_sources),
        },
        "ingest": {
            "health_file": str(ingest_health_file(store.path).path),
            "error": assessment.health_error,
            "health": _plain(assessment.health),
            "ok": None if assessment.health is None else assessment.health.ok,
        },
        "watchdog_checks": _findings(assessment.findings),
        "sources": None if details is None else [_source(s) for s in details.sources],
        "coverage_gaps": None if details is None else _gaps(details),
        "capture_agent": None if details is None else _capture(details.capture, spool),
        "screenshots": None if details is None else _plain(details.screenshots),
        "rows": None if details is None else _plain(details.counts),
        "signals_projection": None if details is None else _projection(details.projection),
        "classification": _plain(report.classification),
        "backups": _backups(report.backups, report.backups_overdue),
        "stable_install": _install(report.install, profile),
        "launch_agents": _launch_agents(report.agents, report.agents_error),
        "stable_watchdog": _watchdog(report.watchdog),
    }


def _iso(at: datetime) -> str:
    return at.astimezone(UTC).isoformat()


def _plain(value: object) -> JSONValue:
    """A value made of JSON types: enums by lowercase name, times in UTC ISO form, records as
    objects of their fields, sets as sorted lists."""
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Enum):
        return value.name.lower()
    if isinstance(value, datetime):
        return _iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return {field.name: _plain(getattr(value, field.name)) for field in fields(value)}
    if isinstance(value, Mapping):
        items = cast(Mapping[object, object], value).items()
        return {str(_plain(key)): _plain(item) for key, item in items}
    if isinstance(value, frozenset | set):
        return sorted((_plain(item) for item in cast(Collection[object], value)), key=str)
    if isinstance(value, list | tuple):
        members = cast(Collection[object], value)
        names: tuple[str, ...] | None = getattr(members, "_fields", None)
        if names is not None:
            return {name: _plain(getattr(members, name)) for name in names}
        return [_plain(item) for item in members]
    raise TypeError(f"no JSON form for {type(value).__name__}")


def _projection(projection: ProjectionState) -> JSONObject:
    return {"stored": projection.stored, "code": projection.code, "current": projection.current}


def _database(store: OpenedStore) -> JSONObject:
    size: int | None = None
    wal: int | None = None
    if store.state not in (StoreState.MISSING, StoreState.BUSY, StoreState.UNREADABLE):
        size, wal = db_bytes(store.path)
    return {
        "path": str(store.path),
        "state": _plain(store.state),
        "created": store.state is not StoreState.MISSING,
        "size_bytes": size,
        "wal_bytes": wal,
        "schema_version": store.version,
        "supported_schema_version": store.supported,
        "error": store.error,
    }


def _findings(
    findings: Sequence[Finding], notified: Mapping[Check, datetime] | None = None
) -> list[JSONValue]:
    shown: list[JSONValue] = []
    for found in findings:
        at = (notified or {}).get(found.check)
        shown.append(
            {
                "check": _plain(found.check),
                "state": _plain(found.verdict),
                "reason": _plain(found.reason),
                "last_seen": _plain(found.last_seen),
                "detail": found.detail,
                "notified_at": _plain(at),
            }
        )
    return shown


def _source(summary: SourceSummary) -> JSONObject:
    return {
        "source": summary.source,
        "observations": summary.observation_count,
        "earliest_started_at": _plain(summary.earliest_started_at),
        "latest_ended_at": _plain(summary.latest_ended_at),
        "settled_until": _plain(summary.settled_until),
        "advanced_at": _plain(summary.advanced_at),
    }


def _gap(gap: Gap, cause: Enum | None = None) -> JSONObject:
    shown: JSONObject = {
        "state": UNOBSERVED,
        "start": _iso(gap.start),
        "end": _iso(gap.end),
        "seconds": gap.seconds,
    }
    if cause is not None:
        shown["cause"] = _plain(cause)
    return shown


def _span(start: datetime, end: datetime) -> JSONObject:
    return {"start": _iso(start), "end": _iso(end)}


def _gaps(details: StoreDetails) -> JSONObject:
    checked: list[JSONValue] = []
    for found in details.gaps:
        if isinstance(found, CaptureGaps):
            coverage = found.coverage
            checked.append(
                {
                    "source": WINDOW_TEXT_SOURCE,
                    "judged_from": AFK_SOURCE,
                    "span": None if coverage is None else _span(coverage.start, coverage.end),
                    "gaps": [_gap(gap, cause) for gap, cause in found.gaps],
                }
            )
        elif isinstance(found, JudgedElsewhere):
            checked.append({"source": found.source, "judged_from": found.by, "span": None})
        else:
            span = found.span
            checked.append(
                {
                    "source": found.summary.source,
                    "span": None if span is None else _span(*span),
                    "checkable": found.checkable,
                    "gaps": [_gap(gap) for gap in found.gaps],
                }
            )
    return {
        "min_gap_seconds": MIN_GAP_SECONDS,
        "window_seconds": STATUS_WINDOW.total_seconds(),
        "sources": checked,
    }


def _capture(health: CaptureHealth, spool_path: Path) -> JSONObject:
    backlog = health.spool
    return {
        "reported": health.reported,
        "last_capture": _plain(health.last_capture),
        "last_record": _plain(health.last_record),
        "paused_since": _plain(health.paused_since),
        "spool": {
            "path": str(spool_path),
            "error": health.spool_error,
            "waiting": None if backlog is None else backlog.waiting,
            "oldest_finished_at": None if backlog is None else _plain(backlog.oldest_finished_at),
            "unreadable": None if backlog is None else backlog.unreadable,
        },
        "today": _plain(health.today) if health.reported else None,
        "app_agreement": _agreement(health),
    }


def _agreement(health: CaptureHealth) -> JSONValue:
    agreement = health.agreement
    if agreement is None:
        return None
    return {
        "matched": agreement.matched,
        "differ": agreement.differ,
        "unjudged": agreement.unjudged,
        "spans": agreement.spans,
        "pairs": [
            {"captured": captured, "seen": seen, "count": n}
            for captured, seen, n in agreement.pairs
        ],
    }


def _kept(kept: KeptBackup) -> JSONObject:
    return {
        "day": _plain(kept.day),
        "taken_at": _iso(kept.taken_at),
        "size_bytes": kept.size,
        "path": str(kept.path),
    }


def _backups(kept: BackupInventory, overdue: bool) -> JSONObject:
    return {
        "folder": str(kept.folder),
        "overdue": overdue,
        "daily": [_kept(backup) for backup in kept.daily],
        "pre_update": [_kept(backup) for backup in kept.pre_update],
    }


def _install(install: InstallDetails, profile: Profile) -> JSONObject:
    return {
        "this_run": _plain(profile),
        "current": _plain(install.current),
        "previous": _plain(install.previous),
        "agent": _plain(install.agent),
        "agent_record_error": install.agent_record_error,
        "agent_fallback": _plain(install.agent_fallback),
        "last_update": _plain(install.last_update),
        "update_log_error": install.update_log_error,
    }


def _launch_agents(statuses: list[AgentStatus] | None, error: str | None) -> JSONObject:
    agents: list[JSONValue] | None = None
    if statuses is not None:
        agents = [
            {
                "name": status.name,
                "label": status.label,
                "installed": status.installed,
                "loaded": status.loaded,
                "pid": None if status.state is None else status.state.pid,
            }
            for status in statuses
        ]
    return {"error": error, "agents": agents}


def _watchdog(saved: SavedWatchdog) -> JSONObject:
    state = saved.state
    return {
        "state_file": str(saved.path),
        "error": saved.error,
        "last_run": _plain(state.ran_at),
        "findings": _findings(state.findings, state.notified),
        "reopens": _plain(saved.reopens),
        "reopen_limit": REOPEN_LIMIT,
        "errors": list(state.errors),
        "stopped": saved.stopped,
    }
