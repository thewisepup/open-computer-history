from __future__ import annotations

from computer_history.scrub.gitleaks import rule_set
from computer_history.scrub.markers import replace_spans
from computer_history.scrub.url import url_spans


def scrub_secrets(text: str) -> str:
    """The text with every secret the rules find replaced by a typed marker."""
    return replace_spans(text, [*rule_set().spans(text), *url_spans(text)])
