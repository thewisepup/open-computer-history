from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

from computer_history.sources.capture_spool import read_config_section
from computer_history.watchdog.checks import Check

WATCHDOG_KEY = "watchdog"
DEFAULT_SILENT_MINUTES = 5
MIN_SILENT_MINUTES = 1
MAX_SILENT_MINUTES = 1440
CONFIG_KEYS = {
    Check.CAPTURE_AGENT: "capture_agent_minutes",
    Check.ACTIVITYWATCH: "activitywatch_minutes",
    Check.BACKEND: "backend_minutes",
}


def _defaults() -> dict[Check, timedelta]:
    return {check: timedelta(minutes=DEFAULT_SILENT_MINUTES) for check in Check}


@dataclass(frozen=True)
class Thresholds:
    silent_after: dict[Check, timedelta] = field(default_factory=_defaults)
    problems: tuple[str, ...] = ()


def read_thresholds(config: Path) -> Thresholds:
    silent_after = _defaults()
    section = read_config_section(config, WATCHDOG_KEY, CONFIG_KEYS.values())
    problems = list(section.problems)
    for check, key in CONFIG_KEYS.items():
        if key not in section.values:
            continue
        value = section.values[key]
        if (
            isinstance(value, int | float)
            and not isinstance(value, bool)
            and MIN_SILENT_MINUTES <= value <= MAX_SILENT_MINUTES
        ):
            silent_after[check] = timedelta(minutes=value)
            continue
        problems.append(
            f"{WATCHDOG_KEY}.{key} must be a number of minutes from {MIN_SILENT_MINUTES} to"
            f" {MAX_SILENT_MINUTES}, using {DEFAULT_SILENT_MINUTES}"
        )
    return Thresholds(silent_after, tuple(problems))
