from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import cast

from computer_history.classify.backfill import backfill_command, horizon_start
from computer_history.classify.spend import SpendCap, call_estimate, period_start
from computer_history.classify.windows import SETTLED_STREAMS
from computer_history.host import Host, HostError
from computer_history.logs import fields
from computer_history.store import (
    CapLimit,
    capped_runs_since,
    first_observation_at,
    grid_floor,
    replace_atomically,
    windows_to_do,
)

NEEDS_YOU_FILE_NAME = "needs-you.json"
MONTHS_LOOKED_AT = 3
CAPPED_MONTHS_BEFORE_ALERT = 2

log = logging.getLogger(__name__)


class NeedsYouKind(Enum):
    UNLABELLED = "unlabelled"
    CAP_TOO_LOW = "cap too low"


@dataclass(frozen=True)
class UnlabelledTime:
    """Windows past the horizon still to do, which only classify-backfill labels, with the
    command for them and what it costs at most."""

    start: datetime
    end: datetime
    windows: int
    estimate_usd: float
    command: str
    kind: NeedsYouKind = field(default=NeedsYouKind.UNLABELLED, init=False)


@dataclass(frozen=True)
class CapTooLow:
    """The local months among the last three in which a run stopped at the monthly cap."""

    months: tuple[date, ...]
    monthly_usd: float
    kind: NeedsYouKind = field(default=NeedsYouKind.CAP_TOO_LOW, init=False)


NeedsYou = UnlabelledTime | CapTooLow


def needs_you(
    conn: sqlite3.Connection, now: datetime, horizon: timedelta, cap: SpendCap
) -> tuple[NeedsYou, ...]:
    """What classification needs Brandon for, derived from the store, writing nothing."""
    items: list[NeedsYou] = []
    unlabelled = _unlabelled(conn, now, horizon)
    if unlabelled is not None:
        items.append(unlabelled)
    months = _capped_months(conn, now)
    if len(months) >= CAPPED_MONTHS_BEFORE_ALERT:
        items.append(CapTooLow(months, cap.monthly_usd))
    return tuple(items)


def needs_you_file(db_path: Path) -> Path:
    return db_path.parent / NEEDS_YOU_FILE_NAME


def notify_needs_you(items: tuple[NeedsYou, ...], path: Path, host: Host) -> None:
    """Notify each item not notified since it last appeared, remembering them in the file."""
    notified = _notified(path)
    kept = {kind for kind in notified if kind in {item.kind for item in items}}
    for item in items:
        if item.kind in kept:
            continue
        try:
            host.notify(notice(item))
        except HostError as exc:
            log.warning("notification not shown", extra=fields(error=str(exc)))
            continue
        log.info("needs-you item notified", extra=fields(needs_you=item.kind.value))
        kept.add(item.kind)
    if kept != notified:
        state = json.dumps({"notified": sorted(kind.value for kind in kept)})
        replace_atomically(path, lambda staged: staged.write_text(state))


def notice(item: NeedsYou) -> str:
    match item:
        case UnlabelledTime():
            what = (
                f"{item.windows:,} windows before {item.end.astimezone():%Y-%m-%d %H:%M} are"
                " unlabelled, past the horizon"
            )
        case CapTooLow():
            what = (
                f"the monthly spend cap was hit in {len(item.months)} of the last"
                f" {MONTHS_LOOKED_AT} months"
            )
    return f"Classification needs you: {what}. Run `computer-history status`."


def _unlabelled(
    conn: sqlite3.Connection, now: datetime, horizon: timedelta
) -> UnlabelledTime | None:
    first = first_observation_at(conn, SETTLED_STREAMS)
    end = horizon_start(now, horizon)
    if first is None or grid_floor(first) >= end:
        return None
    start = grid_floor(first)
    windows = windows_to_do(conn, start, end)
    if not windows:
        return None
    return UnlabelledTime(
        start, end, windows, call_estimate(conn, windows, now), backfill_command(start, end)
    )


def _capped_months(conn: sqlite3.Connection, now: datetime) -> tuple[date, ...]:
    """The months, oldest first, from runs capped since each month's start: a month had one when
    more runs were capped since its start than since the next month's."""
    starts = [period_start(CapLimit.MONTHLY, now)]
    while len(starts) < MONTHS_LOOKED_AT:
        starts.append(period_start(CapLimit.MONTHLY, starts[-1] - timedelta(days=1)))
    since = [capped_runs_since(conn, start, CapLimit.MONTHLY) for start in starts]
    return tuple(
        start.date()
        for i, start in reversed(list(enumerate(starts)))
        if since[i] > (since[i - 1] if i else 0)
    )


def _notified(path: Path) -> set[NeedsYouKind]:
    """The kinds already notified, none when the file is missing or unreadable."""
    try:
        state: object = json.loads(path.read_text())
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as exc:
        log.warning("needs-you file unreadable", extra=fields(error=str(exc)))
        return set()
    known = {kind.value: kind for kind in NeedsYouKind}
    notified = cast(dict[str, object], state).get("notified") if isinstance(state, dict) else None
    if not isinstance(notified, list):
        return set()
    return {
        known[value]
        for value in cast(list[object], notified)
        if isinstance(value, str) and value in known
    }
