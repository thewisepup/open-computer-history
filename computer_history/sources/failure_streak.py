"""A failure streak: failures in a row, kept in a health file beside the database, alerting at a
threshold, while it lasts and when it ends. Ingest's watch loop and classification's runs each
keep one, naming what they count."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path

from computer_history.host import Host, HostError
from computer_history.logs import fields
from computer_history.store import replace_atomically, to_utc

__all__ = [
    "FailureStreak",
    "HealthFile",
    "Recovery",
    "StreakAlert",
    "StreakHealth",
    "StreakSubject",
    "notify_streak",
]

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class StreakHealth:
    """The last counted attempt and the failure streak it leaves."""

    cycle_at: datetime
    consecutive_failures: int = 0
    failing_since: datetime | None = None
    last_success_at: datetime | None = None
    last_error: str | None = None
    alerted_at: datetime | None = None
    sources_unavailable: bool = False

    @property
    def ok(self) -> bool:
        return self.consecutive_failures == 0


@dataclass(frozen=True)
class HealthFile:
    """A failure streak's health file, rewritten whole after every attempt it counts."""

    path: Path

    @classmethod
    def beside(cls, db_path: Path, name: str) -> HealthFile:
        return cls(db_path.parent / name)

    def read(self) -> tuple[StreakHealth | None, str | None]:
        """The saved health, None before anything saved one, with why the file could not be read
        as one."""
        try:
            return _parsed(self.path.read_text(encoding="utf-8")), None
        except FileNotFoundError:
            return None, None
        except RecursionError as exc:
            return None, f"not a health file: {exc!r}"
        except (OSError, ValueError) as exc:
            return None, str(exc)

    def write(self, health: StreakHealth) -> None:
        """Replace the file in one step."""
        fields = asdict(health).items()
        doc = {k: v.isoformat() if isinstance(v, datetime) else v for k, v in fields}
        text = json.dumps(doc, indent=2) + "\n"
        replace_atomically(self.path, lambda staged: staged.write_text(text, encoding="utf-8"))


def _parsed(text: str) -> StreakHealth:
    doc = json.loads(text)
    try:
        unavailable = doc.get("sources_unavailable", False)
        if not isinstance(unavailable, bool):
            raise TypeError(f"sources_unavailable is {unavailable!r}, not true or false")
        return StreakHealth(
            cycle_at=to_utc(doc["cycle_at"]),
            consecutive_failures=int(doc["consecutive_failures"]),
            failing_since=_time(doc.get("failing_since")),
            last_success_at=_time(doc.get("last_success_at")),
            last_error=doc.get("last_error"),
            alerted_at=_time(doc.get("alerted_at")),
            sources_unavailable=unavailable,
        )
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"not a health file: {exc!r}") from exc


def _time(value: str | None) -> datetime | None:
    return None if value is None else to_utc(value)


@dataclass(frozen=True)
class Recovery:
    failed_cycles: int
    failing_since: datetime


@dataclass(frozen=True)
class StreakSubject:
    """What a failure streak counts: its name and unit in notifications, how many failures in a
    row it alerts at, and how long before it alerts again while they last."""

    name: str
    unit: str
    alert_after: int
    repeat: timedelta


@dataclass(frozen=True)
class StreakAlert:
    subject: StreakSubject
    failures: int
    ended: bool = False

    @property
    def message(self) -> str:
        """The notification text, which names the streak and never its error."""
        if self.ended:
            return f"{self.subject.name} recovered."
        return (
            f"{self.subject.name} failing for {self.failures:,} {self.subject.unit}."
            " Run `computer-history status`."
        )


def notify_streak(host: Host, alert: StreakAlert) -> None:
    """Show the alert through the host adapter, logging a notification it could not show."""
    try:
        host.notify(alert.message)
    except HostError as exc:
        log.warning("notification not shown", extra=fields(error=str(exc)))


class FailureStreak:
    """Counts failures in a row, carrying on from the health file and saving it after each; an
    unreadable file is logged and the streak starts afresh.

    It alerts at the threshold, at most once per repeat while failures last, and when they end.
    """

    def __init__(
        self,
        file: HealthFile,
        subject: StreakSubject,
        *,
        notify: Callable[[StreakAlert], None] | None,
    ) -> None:
        self._file = file
        self._notify = notify
        self._subject = subject
        self.health, unreadable = file.read()
        if unreadable is not None:
            log.warning(
                "%s health unreadable, starting afresh",
                subject.name,
                extra=fields(error=unreadable, file=str(file.path)),
            )

    @property
    def failures(self) -> int:
        return 0 if self.health is None else self.health.consecutive_failures

    def succeeded(self, at: datetime) -> Recovery | None:
        """End any streak, saying how long it lasted."""
        before, failures = self.health, self.failures
        recovery = None
        if before is not None and before.failing_since is not None and failures:
            recovery = Recovery(failures, before.failing_since)
        self.health = StreakHealth(at, last_success_at=at)
        if before is not None and before.alerted_at is not None:
            self._send(StreakAlert(self._subject, failures, ended=True))
        self._save(self.health)
        return recovery

    def failed(self, at: datetime, error: str, *, sources_unavailable: bool = False) -> None:
        """Count one more failure, alerting when the streak reaches the threshold or lasts."""
        before, failures = self.health, self.failures
        alerted = None if before is None else before.alerted_at
        since = before.failing_since if before is not None and failures else None
        due = failures + 1 >= self._subject.alert_after and (
            alerted is None or at - alerted >= self._subject.repeat
        )
        self.health = StreakHealth(
            at,
            failures + 1,
            since or at,
            None if before is None else before.last_success_at,
            error,
            at if due else alerted,
            sources_unavailable,
        )
        if due:
            self._send(StreakAlert(self._subject, failures + 1))
        self._save(self.health)

    def _save(self, health: StreakHealth) -> None:
        try:
            self._file.write(health)
        except OSError as exc:
            log.warning(
                "failure streak not saved", extra=fields(error=str(exc), file=str(self._file.path))
            )

    def _send(self, alert: StreakAlert) -> None:
        if self._notify is not None:
            self._notify(alert)
