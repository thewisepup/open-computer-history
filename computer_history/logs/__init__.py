"""Logging for every command: set up once by the CLI, read back by `computer-history logs`.

config.py      one setup per run: the run id and command on every record, text
     |         to stderr, JSON lines to the log folder
rotation.py    the JSON log file, size-rotated, shared by every running process
formatters.py  a record as one JSON line or one text line, control characters escaped
     |
query.py       the JSON lines read back across the rotated files, filtered
fields.py      the typed field names a record's extra= may carry
units.py       what every unit of work's records share: one summary record
               (`unit`), outcomes, progress cadence
"""

from computer_history.logs.config import (
    DEV_LOG_FOLDER_NAME,
    LEVEL_NAMES,
    LOG_BACKUPS,
    LOG_DIR_ENV_VAR,
    LOG_FILE_NAME,
    LOG_FOLDER_NAME,
    LOG_LEVEL_ENV_VAR,
    PACKAGE_LOGGER,
    configure,
    default_log_dir,
    reset,
    resolve_level,
    resolve_log_dir,
)
from computer_history.logs.fields import Fields, fields
from computer_history.logs.formatters import (
    SHOWN_FIELD,
    JsonFormatter,
    TextFormatter,
    escape,
    text_line,
)
from computer_history.logs.query import LEVELS, LogRecords, log_files
from computer_history.logs.rotation import SharedRotatingFileHandler
from computer_history.logs.units import PROGRESS_RECORDS, Outcome, Run, progress_step, unit

__all__ = [
    "DEV_LOG_FOLDER_NAME",
    "LEVELS",
    "LEVEL_NAMES",
    "LOG_BACKUPS",
    "LOG_DIR_ENV_VAR",
    "LOG_FILE_NAME",
    "LOG_FOLDER_NAME",
    "LOG_LEVEL_ENV_VAR",
    "PACKAGE_LOGGER",
    "PROGRESS_RECORDS",
    "SHOWN_FIELD",
    "Fields",
    "JsonFormatter",
    "LogRecords",
    "Outcome",
    "Run",
    "SharedRotatingFileHandler",
    "TextFormatter",
    "configure",
    "default_log_dir",
    "escape",
    "fields",
    "log_files",
    "progress_step",
    "reset",
    "resolve_level",
    "resolve_log_dir",
    "text_line",
    "unit",
]
