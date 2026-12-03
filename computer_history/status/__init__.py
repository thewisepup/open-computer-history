"""What `status` shows, as one value the CLI only formats.

store, spool, ActivityWatch, ingest health, watchdog state and thresholds
    |
    v
watchdog's assess: the capture agent, ActivityWatch, the backend
    |
    |    store (sources, gaps, capture health, screenshots, counts, signals
    |    projection version), the classifier's API key, where classification
    |    stands, its runs' failure streak and its needs-you items, backups,
    |    stable install, LaunchAgents, stable watchdog state
    v        v
report.py    builds StatusReport from both, writing nothing
    |
    v
the status command in cli/ prints it
"""

from computer_history.status.report import (
    ApiKeyState,
    CaptureGaps,
    ClassificationDetails,
    InstallDetails,
    JudgedElsewhere,
    SavedWatchdog,
    StatusReport,
    StoreDetails,
    status_report,
)

__all__ = [
    "ApiKeyState",
    "CaptureGaps",
    "ClassificationDetails",
    "InstallDetails",
    "JudgedElsewhere",
    "SavedWatchdog",
    "StatusReport",
    "StoreDetails",
    "status_report",
]
