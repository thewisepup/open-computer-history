from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import cast

from computer_history.classify.past_horizon import backfill_command, horizon_start, to_do_before
from computer_history.classify.spend import SpendCap, period_start
from computer_history.failures import LIBRARY_FAILURES, named
from computer_history.host import Host, HostError
from computer_history.logs import fields
from computer_history.store import Profile, replace_atomically
from computer_history.store.classification import CapLimit, capped_runs_since

NEEDS_YOU_FILE_NAME = "needs-you.json"
MONTHS_LOOKED_AT = 3
CAPPED_MONTHS_BEFORE_ALERT = 2

log = logging.getLogger(__name__)


class NeedsYouKind(Enum):
    UNLABELLED = "unlabelled"
    CAP_TOO_LOW = "cap_too_low"


@dataclass(frozen=True)
class UnlabelledTime:
    """Windows past the horizon still to do, with the command that labels them."""

    start: datetime
    end: datetime
    windows: int
    estimate_usd: float
    command: str
    kind: NeedsYouKind = field(default=NeedsYouKind.UNLABELLED, init=False)


@dataclass(frozen=True)
class CapTooLow:
    """The months among the last three in which a run stopped at the monthly cap."""

    months: tuple[date, ...]
    monthly_usd: float
    kind: NeedsYouKind = field(default=NeedsYouKind.CAP_TOO_LOW, init=False)


NeedsYou = UnlabelledTime | CapTooLow


def needs_you(
    conn: sqlite3.Connection,
    db_path: Path,
    profile: Profile,
    *,
    now: datetime,
    horizon: timedelta,
    cap: SpendCap,
) -> tuple[NeedsYou, ...]:
    """What classification needs Brandon for, derived from the store, writing nothing."""
    items: list[NeedsYou] = []
    to_do = to_do_before(conn, None, horizon_start(now, horizon), now)
    if to_do is not None and to_do.windows:
        command = backfill_command(to_do.start, to_do.end, db_path, profile)
        items.append(
            UnlabelledTime(to_do.start, to_do.end, to_do.windows, to_do.estimate_usd, command)
        )
    months = _capped_months(conn, now)
    if len(months) >= CAPPED_MONTHS_BEFORE_ALERT:
        items.append(CapTooLow(months, cap.monthly_usd))
    return tuple(items)


def needs_you_text(item: NeedsYou) -> str:
    match item:
        case UnlabelledTime():
            return (
                f"{item.windows:,} windows before {item.end.astimezone():%Y-%m-%d %H:%M} are"
                f" unlabelled, past the horizon; at most ${item.estimate_usd:.2f} to label with"
                f" `{item.command}`"
            )
        case CapTooLow():
            months = ", ".join(f"{month:%Y-%m}" for month in item.months)
            return (
                f"the monthly spend cap was hit in {len(item.months)} of the last"
                f" {MONTHS_LOOKED_AT} months ({months}); raise classifier.monthly_cap_usd"
                f" (now ${item.monthly_usd:.2f}) in the config file"
            )


def notify_needs_you(
    conn: sqlite3.Connection,
    db_path: Path,
    profile: Profile,
    host: Host,
    *,
    now: datetime,
    horizon: timedelta,
    cap: SpendCap,
) -> None:
    """Notify each item once per appearance, logging any failure instead of raising it."""
    try:
        items = needs_you(conn, db_path, profile, now=now, horizon=horizon, cap=cap)
        _notify_new(items, db_path.parent / NEEDS_YOU_FILE_NAME, host)
    except LIBRARY_FAILURES as exc:
        log.warning("needs-you items not checked", extra=fields(error=named(exc)))


def _notify_new(items: tuple[NeedsYou, ...], path: Path, host: Host) -> None:
    notified = _notified(path)
    kept = {kind for kind in notified if kind in {item.kind for item in items}}
    for item in items:
        if item.kind in kept:
            continue
        try:
            host.notify(f"Classification needs you: {needs_you_text(item)}")
        except HostError as exc:
            log.warning("notification not shown", extra=fields(error=str(exc)))
            continue
        log.info("needs-you item notified", extra=fields(needs_you=item.kind))
        kept.add(item.kind)
    if kept != notified:
        state = json.dumps({"notified": sorted(kind.value for kind in kept)})
        replace_atomically(path, lambda staged: staged.write_text(state))


def _capped_months(conn: sqlite3.Connection, now: datetime) -> tuple[date, ...]:
    """The months, oldest first, in which a run stopped at the monthly cap."""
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
