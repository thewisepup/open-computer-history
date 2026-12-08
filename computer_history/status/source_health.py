from __future__ import annotations

from datetime import datetime
from pathlib import Path

from computer_history.classify import SourceHealth
from computer_history.watchdog import Check, Verdict, WatchdogState, running_since, stopped


def source_health(spool: Path, state: WatchdogState, now: datetime) -> SourceHealth:
    """What classification reads of the sources: the spool, the running watchdog's last findings
    of a problem, and since when it has run without a break."""
    judged = () if stopped(state, now) else state.findings
    problems = {found.check: found for found in judged if found.verdict is Verdict.PROBLEM}
    agent = problems.get(Check.CAPTURE_AGENT)
    return SourceHealth(
        spool,
        agent_dead_since=None if agent is None else agent.last_seen,
        activitywatch_down=Check.ACTIVITYWATCH in problems,
        watching_since=running_since(state, now),
    )
