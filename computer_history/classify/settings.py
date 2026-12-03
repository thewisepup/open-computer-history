from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from computer_history.classify.spend import SpendCap
from computer_history.sources.capture_spool import read_config_section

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
TEXT_BUDGET = Setting("text_budget_tokens", 2000, 0, 32000, whole=True)
MIN_CONFIDENCE = Setting("min_confidence", 0.5, 0, 1)
SETTINGS = (DAILY_CAP, MONTHLY_CAP, HORIZON_DAYS, TEXT_BUDGET, MIN_CONFIDENCE)


@dataclass(frozen=True)
class ClassifierSettings:
    """The classifier's spend cap, horizon, text budget and the confidence below which a window
    gets no project, with what was wrong in the config file."""

    cap: SpendCap
    horizon: timedelta
    text_budget_tokens: int
    min_confidence: float
    problems: tuple[str, ...] = ()


def read_settings(config: Path) -> ClassifierSettings:
    """The classifier section of the agent's config file, each bad or missing value replaced by
    its default."""
    section = read_config_section(config, CLASSIFIER_KEY, [s.key for s in SETTINGS])
    problems = list(section.problems)
    chosen: dict[str, float] = {}
    for setting in SETTINGS:
        value = section.values.get(setting.key, setting.default)
        if _accepts(setting, value) and isinstance(value, int | float):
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
        text_budget_tokens=int(chosen[TEXT_BUDGET.key]),
        min_confidence=float(chosen[MIN_CONFIDENCE.key]),
        problems=tuple(problems),
    )


def _accepts(setting: Setting, value: object) -> bool:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    if setting.whole and not float(value).is_integer():
        return False
    return setting.low <= value <= setting.high
