from __future__ import annotations

import contextvars
import logging
import os
import sys
import uuid
from pathlib import Path

from computer_history.logs.fields import fields
from computer_history.logs.formatters import SHOWN_FIELD, JsonFormatter, TextFormatter
from computer_history.logs.rotation import SharedRotatingFileHandler

LOG_DIR_ENV_VAR = "COMPUTER_HISTORY_LOG_DIR"
LOG_LEVEL_ENV_VAR = "COMPUTER_HISTORY_LOG_LEVEL"
LOG_FILE_NAME = "computer-history.jsonl"
LOG_FOLDER_NAME = "computer-history"
DEV_LOG_FOLDER_NAME = "computer-history-dev"
MAX_LOG_BYTES = 10_000_000
LOG_BACKUPS = 5
PACKAGE_LOGGER = "computer_history"
LEVEL_NAMES = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")

_run_id = contextvars.ContextVar("run_id", default="-")
_command = contextvars.ContextVar("command", default="-")
log = logging.getLogger(__name__)


def default_log_dir(*, dev: bool) -> Path:
    return Path.home() / "Library" / "Logs" / (DEV_LOG_FOLDER_NAME if dev else LOG_FOLDER_NAME)


def resolve_log_dir(*, dev: bool) -> Path:
    value = os.environ.get(LOG_DIR_ENV_VAR)
    return Path(value).expanduser() if value else default_log_dir(dev=dev)


def resolve_level(explicit: str | None) -> int | None:
    for name in (explicit, os.environ.get(LOG_LEVEL_ENV_VAR)):
        if name:
            if name.upper() not in LEVEL_NAMES:
                raise ValueError(f"unknown log level {name!r} (one of {', '.join(LEVEL_NAMES)})")
            return logging.getLevelNamesMapping()[name.upper()]
    return None


class _Context(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.run = _run_id.get()
        record.cmd = _command.get()
        return True


def _not_shown(record: logging.LogRecord) -> bool:
    return not getattr(record, SHOWN_FIELD, False)


def configure(command: str, *, level: int | None, long_running: bool, log_dir: Path) -> Path | None:
    """Send the package's records as text to stderr and as JSON lines to the log folder."""
    reset()
    _command.set(command)
    _run_id.set(uuid.uuid4().hex[:8])
    file_level = logging.INFO if level is None else level
    stderr_level = (
        level if level is not None else (logging.INFO if long_running else logging.WARNING)
    )
    package = logging.getLogger(PACKAGE_LOGGER)
    package.setLevel(min(file_level, stderr_level))
    context = _Context()
    stderr = logging.StreamHandler(sys.stderr)
    stderr.setLevel(stderr_level)
    stderr.setFormatter(TextFormatter(full_tracebacks=stderr_level <= logging.DEBUG))
    stderr.addFilter(context)
    stderr.addFilter(_not_shown)
    package.addHandler(stderr)
    path = log_dir / LOG_FILE_NAME
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        file = SharedRotatingFileHandler(path, max_bytes=MAX_LOG_BYTES, backups=LOG_BACKUPS)
    except OSError as exc:
        log.warning("log file unavailable", extra=fields(path=str(path), error=str(exc)))
        return None
    file.setLevel(file_level)
    file.setFormatter(JsonFormatter())
    file.addFilter(context)
    package.addHandler(file)
    return path


def reset() -> None:
    package = logging.getLogger(PACKAGE_LOGGER)
    for handler in list(package.handlers):
        package.removeHandler(handler)
        handler.close()
    package.setLevel(logging.NOTSET)
