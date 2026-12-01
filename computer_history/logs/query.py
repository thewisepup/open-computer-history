from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from computer_history.logs.config import LEVEL_NAMES, LOG_BACKUPS, LOG_FILE_NAME, PACKAGE_LOGGER

LEVELS = {name.lower(): logging.getLevelNamesMapping()[name] for name in LEVEL_NAMES}


def log_files(log_dir: Path) -> list[Path]:
    """The log file and its rotated copies that exist, oldest first."""
    names = [f"{LOG_FILE_NAME}.{n}" for n in range(LOG_BACKUPS, 0, -1)] + [LOG_FILE_NAME]
    return [log_dir / name for name in names if (log_dir / name).is_file()]


@dataclass
class LogRecords:
    """The JSON records in a log folder, oldest first, that match every filter given.

    It counts the lines that are not a JSON record with an ISO time, and the files rotated away
    before they could be read.
    """

    log_dir: Path
    since: datetime | None = None
    level: str = "debug"
    run: str | None = None
    logger: str | None = None
    unreadable_lines: int = 0
    vanished_files: int = 0

    def __iter__(self) -> Iterator[dict[str, object]]:
        floor = LEVELS[self.level]
        for path in log_files(self.log_dir):
            try:
                for doc in self._records(path):
                    if LEVELS.get(str(doc.get("level")), 0) < floor:
                        continue
                    if self.run is not None and doc.get("run") != self.run:
                        continue
                    if self.logger is not None and not _under(
                        str(doc.get("logger", "")), self.logger
                    ):
                        continue
                    yield doc
            except FileNotFoundError:
                self.vanished_files += 1

    def _records(self, path: Path) -> Iterator[dict[str, object]]:
        since = self.since
        if since is not None and datetime.fromtimestamp(path.stat().st_mtime, UTC) < since:
            return
        with path.open(encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if not line.strip() or not line.endswith("\n"):
                    continue
                doc = _parse(line)
                at = None if doc is None else _time(doc.get("ts"))
                if doc is None or at is None:
                    self.unreadable_lines += 1
                elif since is None or at >= since:
                    yield doc


def _parse(line: str) -> dict[str, object] | None:
    try:
        doc: object = json.loads(line)
    except ValueError:
        return None
    return cast("dict[str, object]", doc) if isinstance(doc, dict) else None


def _under(name: str, prefix: str) -> bool:
    short = name.removeprefix(f"{PACKAGE_LOGGER}.")
    return any(n == prefix or n.startswith(f"{prefix}.") for n in (name, short))


def _time(ts: object) -> datetime | None:
    if not isinstance(ts, str):
        return None
    try:
        at = datetime.fromisoformat(ts)
    except ValueError:
        return None
    return at if at.tzinfo is not None else None
