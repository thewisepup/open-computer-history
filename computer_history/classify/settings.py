from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from computer_history.classify.spend import SpendCap
from computer_history.sources.capture_spool import number_in_range, read_config_section

CLASSIFIER_KEY = "classifier"


@dataclass(frozen=True)
class Setting:
    """One key of the classifier section: its default and the values it accepts."""

    key: str
    default: float
    low: float
    high: float
    whole: bool = False


DAILY_CAP = Setting("daily_cap_usd", 2, 0, 100)
MONTHLY_CAP = Setting("monthly_cap_usd", 20, 0, 1000)
HORIZON_DAYS = Setting("horizon_days", 14, 1, 365, whole=True)
SETTINGS = (DAILY_CAP, MONTHLY_CAP, HORIZON_DAYS)


@dataclass(frozen=True)
class ClassifierSettings:
    """The classifier's spend cap and horizon, with what was wrong in the config file."""

    cap: SpendCap
    horizon: timedelta
    problems: tuple[str, ...] = ()


def read_settings(config: Path) -> ClassifierSettings:
    """The classifier section of the agent's config file, each bad or missing value replaced by
    its default."""
    section = read_config_section(config, CLASSIFIER_KEY, [s.key for s in SETTINGS])
    problems = list(section.problems)
    chosen: dict[str, float] = {}
    for setting in SETTINGS:
        value = section.values.get(setting.key, setting.default)
        if number_in_range(value, setting.low, setting.high, whole=setting.whole):
            chosen[setting.key] = value
            continue
        kind = "a whole number" if setting.whole else "a number"
        problems.append(
            f"{CLASSIFIER_KEY}.{setting.key} must be {kind} from {setting.low:g} to"
            f" {setting.high:g}, using {setting.default:g}"
        )
        chosen[setting.key] = setting.default
    return ClassifierSettings(
        cap=SpendCap(float(chosen[DAILY_CAP.key]), float(chosen[MONTHLY_CAP.key])),
        horizon=timedelta(days=int(chosen[HORIZON_DAYS.key])),
        problems=tuple(problems),
    )
