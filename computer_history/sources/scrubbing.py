from __future__ import annotations

import json
from typing import Any, cast

from computer_history.scrub import scrub_secrets
from computer_history.store import Signal
from computer_history.text import (
    MAX_SIGNAL_TEXT_LENGTH,
    MAX_TEXT_LENGTH,
    MAX_URL_LENGTH,
    strip_invisible,
)

SCRUBBED_PAST_CAP = 4096


def scrub_signal(signal: Signal) -> Signal:
    """The signal without invisible characters or secrets, each field then cut to its cap."""
    return Signal(
        app=_capped(_visible(signal.app), MAX_TEXT_LENGTH),
        domain=_visible(signal.domain),
        url=_scrubbed(signal.url, MAX_URL_LENGTH),
        title=_scrubbed(signal.title, MAX_TEXT_LENGTH),
        text=_scrubbed(signal.text, MAX_SIGNAL_TEXT_LENGTH),
        extras=None if signal.extras is None else _scrubbed_extras(signal.extras),
    )


def _visible(value: str | None) -> str | None:
    return None if value is None else strip_invisible(value) or None


def _capped(value: str | None, limit: int) -> str | None:
    return None if value is None else value[:limit]


def _scrubbed(value: str | None, limit: int) -> str | None:
    """The value scrubbed before it is cut, so a secret across the cap is replaced whole."""
    if value is None:
        return None
    return scrub_secrets(strip_invisible(value)[: limit + SCRUBBED_PAST_CAP])[:limit] or None


def _scrubbed_extras(extras: str) -> str:
    try:
        data: Any = json.loads(extras)
    except ValueError:
        return scrub_secrets(strip_invisible(extras))
    cleaned = _scrubbed_values(data)
    return extras if cleaned == data else json.dumps(cleaned, sort_keys=True)


def _scrubbed_values(value: Any) -> Any:
    if isinstance(value, str):
        return scrub_secrets(strip_invisible(value))
    if isinstance(value, dict):
        items = cast(dict[str, Any], value).items()
        return {key: _scrubbed_values(item) for key, item in items}
    if isinstance(value, list):
        return [_scrubbed_values(item) for item in cast(list[Any], value)]
    return value
