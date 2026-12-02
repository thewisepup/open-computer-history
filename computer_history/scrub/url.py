"""Credentials gitleaks has no rule for: a URL's user-info and secret-named query parameters."""

from __future__ import annotations

import re
from collections.abc import Iterator

from computer_history.scrub.markers import Priority, Span

URL_CREDENTIAL = "url-credential"
URL_QUERY_SECRET = "url-query-secret"

_USER_INFO = re.compile(
    r"\b[a-z][a-z0-9+.-]{1,20}://([^\s/:@'\"]{1,256}:[^\s/@'\"]{3,256})@",
    re.IGNORECASE | re.ASCII,
)
_SECRET_PARAMETER = re.compile(
    r"[?&;#](?:[\w.-]{0,40}?(?:token|secret|signature|password|passwd|credential)"
    r"|api[_-]?key|apikey|key|sig|pwd|auth)=([^&\s#\"'<>]{12,})",
    re.IGNORECASE | re.ASCII,
)


def url_spans(text: str) -> Iterator[Span]:
    if "://" in text:
        for found in _USER_INFO.finditer(text):
            yield Span(*found.span(1), URL_CREDENTIAL, Priority.URL)
    if "=" in text:
        for found in _SECRET_PARAMETER.finditer(text):
            yield Span(*found.span(1), URL_QUERY_SECRET, Priority.URL)
