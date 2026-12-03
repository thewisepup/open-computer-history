"""The capture spool adapter: the capture agent's window text and screenshot records.

    spool folder (paths.py: --spool-path, $COMPUTER_HISTORY_SPOOL, or beside the database,
          |        with the agent's config file; config.py reads one section of that file
          |        and checks its numbers)
          |
      spool.py      finished *.jsonl files oldest first (never open.part, agent.lock or
          |          last-finished), read with what tells the file apart, removed or set
          |          aside into unreadable/ once stored, unless a later file took the name
      record.py      one line -> a checked record of format v1 (InvalidRecord otherwise);
          |          the kinds each stream takes, and the Mac's sleep and wake moments
          |
      adapter.py     CaptureSpool: ax-text and screenshot streams over the same files,
                     each file removed only once both streams stored it
                     normalize.py: its projectors, stored record -> signal

    For status: backlog.py, window_text.py, coverage.py, agreement.py, screenshots.py

Re-reading a file after a crash between commit and removal stores nothing twice.
"""

from computer_history.sources.capture_spool.adapter import CaptureSpool
from computer_history.sources.capture_spool.agreement import (
    APP_TOLERANCE,
    AppAgreement,
    app_agreement,
)
from computer_history.sources.capture_spool.backlog import SpoolBacklog, spool_backlog
from computer_history.sources.capture_spool.config import number_in_range, read_config_section
from computer_history.sources.capture_spool.coverage import (
    AGENT_ALIVE_WITHIN,
    CAPTURE_TOLERANCE,
    HEARTBEAT_SECONDS,
    Coverage,
    Liveness,
    Span,
    attended_time,
    capture_coverage,
    liveness,
)
from computer_history.sources.capture_spool.paths import (
    SPOOL_ENV_VAR,
    agent_config_path,
    configured_spool_path,
    default_spool_path,
    resolve_spool_path,
)
from computer_history.sources.capture_spool.record import (
    CAPTURE_KIND,
    DUPLICATE_STATUS,
    EXCLUDED_KIND,
    KEPT_STATUS,
    MOMENT_KINDS,
    PAUSED_KIND,
    RECORD_KINDS,
    RESUMED_KIND,
    SCREENSHOT_KIND,
    SCREENSHOT_RECORD_FIELDS,
    SCREENSHOT_SOURCE,
    SLEPT_KIND,
    SPOOL_STREAMS,
    SPOOL_VERSION,
    WINDOW_TEXT_RECORD_FIELDS,
    WINDOW_TEXT_SOURCE,
    WOKE_KIND,
    InvalidRecord,
    parse_record,
)
from computer_history.sources.capture_spool.screenshots import (
    KeptScreenshot,
    MissingPermission,
    ScreenshotHealth,
    ScreenshotTally,
    screenshot_health,
)
from computer_history.sources.capture_spool.spool import (
    UNREADABLE_FOLDER,
    SpoolError,
    finished_files,
)
from computer_history.sources.capture_spool.window_text import (
    DayCounts,
    StoredRecord,
    day_counts,
    newest_stored,
    stored_records,
)

__all__ = [
    "AGENT_ALIVE_WITHIN",
    "APP_TOLERANCE",
    "CAPTURE_KIND",
    "CAPTURE_TOLERANCE",
    "DUPLICATE_STATUS",
    "EXCLUDED_KIND",
    "HEARTBEAT_SECONDS",
    "KEPT_STATUS",
    "MOMENT_KINDS",
    "PAUSED_KIND",
    "RECORD_KINDS",
    "RESUMED_KIND",
    "SCREENSHOT_KIND",
    "SCREENSHOT_RECORD_FIELDS",
    "SCREENSHOT_SOURCE",
    "SLEPT_KIND",
    "SPOOL_ENV_VAR",
    "SPOOL_STREAMS",
    "SPOOL_VERSION",
    "UNREADABLE_FOLDER",
    "WINDOW_TEXT_RECORD_FIELDS",
    "WINDOW_TEXT_SOURCE",
    "WOKE_KIND",
    "AppAgreement",
    "CaptureSpool",
    "Coverage",
    "DayCounts",
    "InvalidRecord",
    "KeptScreenshot",
    "Liveness",
    "MissingPermission",
    "ScreenshotHealth",
    "ScreenshotTally",
    "Span",
    "SpoolBacklog",
    "SpoolError",
    "StoredRecord",
    "agent_config_path",
    "app_agreement",
    "attended_time",
    "capture_coverage",
    "configured_spool_path",
    "day_counts",
    "default_spool_path",
    "finished_files",
    "liveness",
    "newest_stored",
    "number_in_range",
    "parse_record",
    "read_config_section",
    "resolve_spool_path",
    "screenshot_health",
    "spool_backlog",
    "stored_records",
]
