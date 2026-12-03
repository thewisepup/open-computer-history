from __future__ import annotations

import json
import os
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from computer_history.store import Profile, refuse_live_in_dev

SPOOL_ENV_VAR = "COMPUTER_HISTORY_SPOOL"
SPOOL_FOLDER_NAME = "spool"
AGENT_CONFIG_NAME = "agent-config.json"


def configured_spool_path(explicit: str | os.PathLike[str] | None, db_path: Path) -> Path:
    """Pick the spool folder: --spool-path, then $COMPUTER_HISTORY_SPOOL, then beside the
    database.
    """
    for candidate in (explicit, os.environ.get(SPOOL_ENV_VAR)):
        if candidate:
            return Path(candidate).expanduser()
    return default_spool_path(db_path)


def default_spool_path(db_path: Path) -> Path:
    """The spool folder beside the database, where the agent writes when nothing overrides it."""
    return db_path.parent / SPOOL_FOLDER_NAME


def resolve_spool_path(
    explicit: str | os.PathLike[str] | None, db_path: Path, profile: Profile
) -> Path:
    path = configured_spool_path(explicit, db_path)
    default = default_spool_path(db_path)
    refuse_live_in_dev(path, profile, flag="--spool-path", env_var=SPOOL_ENV_VAR, default=default)
    return path


def agent_config_path(db_path: Path) -> Path:
    """The config file the agent, the watchdog and the classifier read sits beside the
    database."""
    return db_path.parent / AGENT_CONFIG_NAME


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
