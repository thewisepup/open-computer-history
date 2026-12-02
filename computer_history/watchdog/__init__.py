"""The watchdog: every minute, is anything that records activity silent?

run.py          one run under a lock: thresholds, check, notify, save the state
    +-- thresholds.py  how long each subject may stay silent, from the agent's config file
    +-- reopening.py   open ActivityWatch when its app is down, at most three times an hour
    +-- assessment.py  gather the spool, database, ActivityWatch and ingest health; judge all three
    |   +-- checks.py  judge the capture agent, ActivityWatch and the backend
    +-- alerts.py      which findings notify: a problem at most hourly, a clear once
    +-- state.py       the state file and lock beside the database
"""

from computer_history.watchdog.assessment import Assessment, assess
from computer_history.watchdog.checks import Check, Finding, Reason, Verdict
from computer_history.watchdog.reopening import REOPEN_LIMIT, recent_reopens
from computer_history.watchdog.run import WatchdogRun, WatchPaths, watch_once
from computer_history.watchdog.state import (
    WatchdogState,
    read_state_or_fresh,
    running_since,
    stopped,
    watchdog_lock_path,
    watchdog_state_path,
)
from computer_history.watchdog.thresholds import read_thresholds

__all__ = [
    "REOPEN_LIMIT",
    "Assessment",
    "Check",
    "Finding",
    "Reason",
    "Verdict",
    "WatchPaths",
    "WatchdogRun",
    "WatchdogState",
    "assess",
    "read_state_or_fresh",
    "read_thresholds",
    "recent_reopens",
    "running_since",
    "stopped",
    "watch_once",
    "watchdog_lock_path",
    "watchdog_state_path",
]
