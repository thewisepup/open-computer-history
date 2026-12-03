from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime

from computer_history.classify.text_budget import app_texts
from computer_history.classify.windows import CapturedText, WindowActivity

DIGEST_VERSION = 2
WINDOW_KEY_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


def window_key(start: datetime) -> str:
    """How a classification window is named to the model and in its reply."""
    return start.astimezone(UTC).strftime(WINDOW_KEY_FORMAT)


def digest(activity: WindowActivity, captures: Sequence[CapturedText], text_budget: int) -> str:
    """The window's coverage, then its apps ranked by attended time with their titles, URLs and
    novel captured text within the text budget."""
    texts = app_texts(activity.apps, captures, text_budget)
    lines = [
        f"[{window_key(activity.start)}] attended {_spoken(activity.attended_seconds)}"
        f" · AFK {_spoken(activity.afk_seconds)}"
        f" · unobserved {_spoken(activity.unobserved_seconds)}"
    ]
    for app in activity.apps:
        line = f"{app.app} ({_spoken(app.seconds)})"
        parts = [_timed(app.titles), _timed(app.urls)]
        shown = " | ".join(part for part in parts if part)
        lines.append(f"{line}: {shown}" if shown else line)
        if text := texts.get(app.app):
            lines.append(f"  text: {text}")
    return "\n".join(lines)


def _timed(items: Sequence[tuple[str, float]]) -> str:
    return "; ".join(f"{name} ({_spoken(seconds)})" for name, seconds in items)


def _spoken(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    if not minutes:
        return f"{rest}s"
    return f"{minutes}m{rest}s" if rest else f"{minutes}m"
