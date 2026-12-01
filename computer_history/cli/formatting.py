from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, time, timedelta
from pathlib import Path

from computer_history.stable import RELEASE_GATE, GateVerdict, version_name
from computer_history.store import DatabaseCopy
from computer_history.watchdog import Check, Finding, Reason, Verdict


def utc_now() -> datetime:
    return datetime.now(UTC)


def duration(seconds: float) -> str:
    """Format seconds like 42s, 3m 12s, 2h 5m or 1d 3h."""
    total = max(0, round(seconds))
    if total < 60:
        return f"{total}s"
    parts: list[str] = []
    for suffix, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        value, total = divmod(total, size)
        if value:
            parts.append(f"{value}{suffix}")
            if len(parts) == 2:
                break
    return " ".join(parts)


def before_now(delta: timedelta, suffix: str = "") -> str:
    """How long before now, with the suffix, or how far ahead of now a negative delta is."""
    seconds = delta.total_seconds()
    if seconds < 0:
        return f"{duration(-seconds)} ahead of now"
    return f"{duration(seconds)}{suffix}"


def ago(value: datetime | None, now: datetime) -> str:
    """Local wall-clock time and how long before now it was, or never when missing."""
    if value is None:
        return "never"
    return f"{when(value)} ({before_now(now - value, ' ago')})"


def plural(noun: str, count: int) -> str:
    return noun if count == 1 else f"{noun}s"


def local_midnight(now: datetime) -> datetime:
    """The start of now's local day, with the offset in force at that midnight."""
    return datetime.combine(now.astimezone().date(), time()).astimezone()


def when(value: datetime | None) -> str:
    """Local wall-clock time, to the minute. A dash when missing."""
    return "-" if value is None else value.astimezone().strftime("%Y-%m-%d %H:%M")


def app_name(value: str | None) -> str:
    """An app name with unprintable characters dropped, or a placeholder when missing."""
    return "(no name)" if value is None else printable(value)


def printable(value: str) -> str:
    """The text with unprintable characters, such as terminal escapes, dropped."""
    return "".join(c for c in value if c.isprintable())


def db_bytes(path: Path) -> tuple[int, int]:
    """The database file's size and its write-ahead log's, 0 when there is none."""
    wal = path.with_name(path.name + "-wal")
    return path.stat().st_size, wal.stat().st_size if wal.exists() else 0


def db_size(path: Path) -> str:
    size, wal = db_bytes(path)
    shown = human_size(size)
    if wal:
        shown += f" + {human_size(wal)} WAL"
    return shown


def human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    value = n / 1024
    for unit in ("KB", "MB"):
        if value < 1024:
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def release_gate_lines(skipped: Iterable[GateVerdict]) -> list[str]:
    """The release gate's checks, then each newer commit skipped and why."""
    lines = [f"Release gate: {', '.join(RELEASE_GATE)}"]
    return lines + [f"  skipped {version_name(v.commit)}: {v.summary}" for v in skipped]


def copy_lines(copy: DatabaseCopy) -> list[str]:
    """Where a database was copied, and its schema, size and passed integrity check."""
    return [
        f"  copied to {copy.target}",
        f"  schema v{copy.schema}, {human_size(copy.size)}, integrity ok",
    ]


def finding_lines(
    findings: tuple[Finding, ...], now: datetime, notified: Mapping[Check, datetime] | None = None
) -> list[str]:
    """Format each finding as a line, with when a notified problem was last notified."""
    width = max((len(found.check.value) for found in findings), default=0)
    lines: list[str] = []
    for found in findings:
        line = f"  {found.check.value:<{width}}  {_judged(found, now)}"
        at = (notified or {}).get(found.check)
        if at is not None and found.verdict is Verdict.PROBLEM:
            line += f", notified {duration((now - at).total_seconds())} ago"
        lines.append(line)
    return lines


def _judged(found: Finding, now: datetime) -> str:
    shown = f"{found.verdict.value}: {found.reason.value}"
    if found.last_seen is not None:
        seen = "since" if found.reason is Reason.UNREACHABLE else "last seen"
        shown += f", {seen} {ago(found.last_seen, now)}"
    if found.detail:
        shown += f" ({found.detail})"
    return shown
