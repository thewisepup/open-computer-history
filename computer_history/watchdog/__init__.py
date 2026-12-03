"""The watchdog: every minute, is anything that records activity silent?

run.py          one run under a lock: thresholds, check, notify, save the state
    +-- thresholds.py  how long each subject may stay silent, from the agent's config file
    +-- reopening.py   open ActivityWatch when its app is down, at most three times an hour
    +-- assessment.py  gather the spool, database, ActivityWatch and ingest health; judge all three
    |   +-- checks.py  judge the capture agent, ActivityWatch and the backend
    +-- alerts.py      which findings notify: a problem at most hourly, a clear once
    +-- state.py       the state file beside the database and the lock a run holds; since
                       when a check's subject is dead, by the running watchdog's last verdict
"""

from computer_history.watchdog.assessment import Assessment, assess
from computer_history.watchdog.checks import Check, Finding, Reason, Verdict
from computer_history.watchdog.reopening import REOPEN_LIMIT, recent_reopens
from computer_history.watchdog.run import WatchdogRun, WatchPaths, watch_once
from computer_history.watchdog.state import (
    WatchdogFile,
    WatchdogState,
    dead_since,
    running_since,
    stopped,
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
    "WatchdogFile",
    "WatchdogRun",
    "WatchdogState",
    "assess",
    "dead_since",
    "read_thresholds",
    "recent_reopens",
    "running_since",
    "stopped",
    "watch_once",
]
