from __future__ import annotations

from computer_history.scrub.gitleaks import rule_set
from computer_history.scrub.markers import cut_before_marker, replace_spans
from computer_history.scrub.url import url_spans

SCRUBBED_PAST_CAP = 4096


def scrub_secrets(text: str) -> str:
    """The text with every secret the rules find replaced by a typed marker."""
    return replace_spans(text, [*rule_set().spans(text), *url_spans(text)])


def scrub_capped(text: str, limit: int) -> str:
    """The scrubbed text cut to limit characters, never through a secret or a marker."""
    window = limit + SCRUBBED_PAST_CAP
    scrubbed = scrub_secrets(text[:window])
    while window < len(text) and len(scrubbed) < limit + SCRUBBED_PAST_CAP:
        window = max(2 * window, window + limit + SCRUBBED_PAST_CAP - len(scrubbed))
        scrubbed = scrub_secrets(text[:window])
    return cut_before_marker(scrubbed, limit)
