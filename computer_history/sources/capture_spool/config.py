from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TypeGuard, cast


@dataclass(frozen=True)
class ConfigSection:
    """The known keys one section of the agent's config file sets, and what was wrong with the
    file or the section."""

    values: Mapping[str, object]
    problems: tuple[str, ...] = ()


def read_config_section(config: Path, section: str, known: Collection[str]) -> ConfigSection:
    """One section of the config file; a missing file or section sets nothing."""
    try:
        whole = json.loads(config.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ConfigSection({})
    except (OSError, ValueError, RecursionError) as exc:
        return ConfigSection({}, (f"cannot read {config}: {exc}, using the defaults",))
    settings = cast(dict[str, object], whole) if isinstance(whole, dict) else {}
    found = settings.get(section, {})
    if not isinstance(found, dict):
        return ConfigSection({}, (f"{section} must be an object, using the defaults",))
    values = cast(dict[str, object], found)
    unknown = sorted(name for name in values if name not in known)
    return ConfigSection(
        {name: value for name, value in values.items() if name in known},
        tuple(f'unknown key "{section}.{name}" ignored' for name in unknown),
    )


def number_in_range(
    value: object, low: float, high: float, *, whole: bool = False
) -> TypeGuard[int | float]:
    """Whether a config value is a number (a whole one when asked) from low to high."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    if not low <= value <= high:
        return False
    return not whole or isinstance(value, int) or value.is_integer()
