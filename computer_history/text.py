from __future__ import annotations

import re
from urllib.parse import urlsplit

MAX_TEXT_LENGTH = 2000
MAX_SIGNAL_TEXT_LENGTH = 10_000
MAX_URL_LENGTH = 4096
INVISIBLE_CHARACTERS = (
    "\u061c\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff\U000e0000-\U000e007f"
)

_URL_CONTROL_CHARS = dict.fromkeys([*range(0x20), 0x7F])
_INVISIBLE = re.compile(f"[\x07\x1b{INVISIBLE_CHARACTERS}]")
_MATCH_KEY_SEPARATORS = re.compile(r"[\s_-]+")


def clean_text(value: object, limit: int | None = MAX_TEXT_LENGTH) -> str | None:
    if not isinstance(value, str):
        return None
    return " ".join(_replace_lone_surrogates(value).split())[:limit] or None


def clean_url(value: str | None) -> str | None:
    if value is None:
        return None
    return _sanitize_url(value) or None


def strip_invisible(value: str) -> str:
    """The text without zero-width, bidi-control, Unicode tag, ESC and BEL characters."""
    return _INVISIBLE.sub("", value)


def duration(seconds: float) -> str:
    """The span in its two largest units, such as 1h 5m."""
    total = max(0, round(seconds))
    if total < 60:
        return f"{total}s"
    parts: list[str] = []
    for suffix, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        value, total = divmod(total, size)
        if value:
            parts.append(f"{value}{suffix}")
            if len(parts) == 2:
                break
    return " ".join(parts)


def match_key(name: str) -> str:
    """The name lowercased and trimmed, with runs of spaces, - and _ collapsed to one space."""
    return _MATCH_KEY_SEPARATORS.sub(" ", name.lower()).strip()


def extract_domain(url: str | None) -> str | None:
    """The lowercased host of a web URL without port or leading www, or None for non-web URLs."""
    if not url:
        return None
    try:
        parts = urlsplit(_sanitize_url(url))
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    host = host.rstrip(".")
    if host.startswith("www."):
        host = host[len("www.") :]
    return host or None


def _sanitize_url(value: str) -> str:
    return _replace_lone_surrogates(value).translate(_URL_CONTROL_CHARS).strip(" ")


def _replace_lone_surrogates(value: str) -> str:
    return value.encode("utf-8", "replace").decode("utf-8")
