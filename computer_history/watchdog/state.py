from __future__ import annotations

import fcntl
import json
from collections.abc import Generator, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from computer_history.classify import SourceHealth
from computer_history.store import replace_atomically
from computer_history.watchdog.checks import Check, Finding, Reason, Verdict

WATCHDOG_STATE_NAME = "watchdog.json"
WATCHDOG_LOCK_NAME = ".watchdog.lock"
WATCH_GAP = timedelta(minutes=3)


@dataclass(frozen=True)
class WatchdogState:
    ran_at: datetime | None = None
    watching_since: datetime | None = None
    findings: tuple[Finding, ...] = ()
    notified: dict[Check, datetime] = field(default_factory=lambda: {})
    open: frozenset[Check] = frozenset()
    reopened: tuple[datetime, ...] = ()
    unreachable_since: datetime | None = None
    logged: dict[str, datetime] = field(default_factory=lambda: {})
    errors: tuple[str, ...] = ()


def stopped(state: WatchdogState, now: datetime) -> bool:
    """Whether the watchdog has gone longer without a run than its every-minute schedule allows."""
    return state.ran_at is None or now - state.ran_at > WATCH_GAP


def running_since(state: WatchdogState, now: datetime) -> datetime | None:
    return None if stopped(state, now) else state.watching_since


def source_health(
    spool: Path, state: WatchdogState, now: datetime, judged: Iterable[Finding] | None = None
) -> SourceHealth:
    """What classification reads of the sources: the problems among the findings judged, else
    among the running watchdog's last ones, and since when the watchdog has run without a break."""
    if judged is None:
        judged = () if stopped(state, now) else state.findings
    problems = {found.check: found for found in judged if found.verdict is Verdict.PROBLEM}
    agent = problems.get(Check.CAPTURE_AGENT)
    return SourceHealth(
        spool,
        agent_dead_since=None if agent is None else agent.last_seen,
        activitywatch_down=Check.ACTIVITYWATCH in problems,
        watching_since=running_since(state, now),
    )


@dataclass(frozen=True)
class WatchdogFile:
    """The watchdog's state file beside a database, and the lock a run holds while it writes it."""

    path: Path

    @classmethod
    def beside(cls, db_path: Path) -> WatchdogFile:
        return cls(db_path.parent / WATCHDOG_STATE_NAME)

    def read(self) -> tuple[WatchdogState, str | None]:
        """The saved state, or a fresh one with why the file could not be read."""
        try:
            return _read(self.path) or WatchdogState(), None
        except (OSError, ValueError) as exc:
            return WatchdogState(), str(exc)

    def write(self, state: WatchdogState) -> None:
        """Replace the file in one step."""
        _write(self.path, state)

    @contextmanager
    def holding(self) -> Generator[bool, None, None]:
        """Take the lock without waiting: True while held, False if another run holds it."""
        with (self.path.parent / WATCHDOG_LOCK_NAME).open("a") as held:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            try:
                yield True
            finally:
                fcntl.flock(held, fcntl.LOCK_UN)


def _read(path: Path) -> WatchdogState | None:
    if not path.exists():
        return None
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return WatchdogState(
            ran_at=_time(saved["ran_at"]),
            watching_since=_time(saved["watching_since"]),
            findings=tuple(_finding(found) for found in saved["findings"]),
            notified={Check(name): _required(at) for name, at in saved["notified"].items()},
            open=frozenset(Check(name) for name in saved["open"]),
            reopened=tuple(_required(at) for at in saved["reopened"]),
            unreachable_since=_time(saved["unreachable_since"]),
            logged={str(message): _required(at) for message, at in saved["logged"].items()},
            errors=tuple(str(error) for error in saved["errors"]),
        )
    except (KeyError, TypeError, AttributeError, RecursionError) as exc:
        raise ValueError(f"{path} is not the watchdog's state: {exc!r}") from exc


def _write(path: Path, state: WatchdogState) -> None:
    saved = {
        "ran_at": _iso(state.ran_at),
        "watching_since": _iso(state.watching_since),
        "findings": [
            {
                "check": found.check.value,
                "verdict": found.verdict.value,
                "reason": found.reason.value,
                "last_seen": _iso(found.last_seen),
                "detail": found.detail,
            }
            for found in state.findings
        ],
        "notified": {check.value: at.isoformat() for check, at in state.notified.items()},
        "open": sorted(check.value for check in state.open),
        "reopened": [at.isoformat() for at in state.reopened],
        "unreachable_since": _iso(state.unreachable_since),
        "logged": {message: at.isoformat() for message, at in state.logged.items()},
        "errors": list(state.errors),
    }
    text = json.dumps(saved, indent=1)
    replace_atomically(path, lambda staged: staged.write_text(text, encoding="utf-8"))


def _finding(saved: dict[str, Any]) -> Finding:
    detail = saved["detail"]
    return Finding(
        Check(saved["check"]),
        Verdict(saved["verdict"]),
        Reason(saved["reason"]),
        _time(saved["last_seen"]),
        None if detail is None else str(detail),
    )


def _iso(value: datetime | None) -> str | None:
    return None if value is None else value.isoformat()


def _time(value: Any) -> datetime | None:
    return None if value is None else _required(value)


def _required(value: Any) -> datetime:
    parsed = datetime.fromisoformat(str(value))
    if parsed.tzinfo is None:
        raise ValueError(f"{value!r} has no time zone")
    return parsed
