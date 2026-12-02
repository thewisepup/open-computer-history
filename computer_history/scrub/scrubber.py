from __future__ import annotations

from computer_history.scrub.gitleaks import GENERIC_RULE, rule_set
from computer_history.scrub.markers import replace_spans
from computer_history.scrub.url import url_spans


def scrub_secrets(text: str) -> str:
    """The text with every API key, token and password replaced by a typed marker, labelled by
    a named rule before a URL rule before gitleaks' generic rule where several find one secret.
    """
    found = list(rule_set().spans(text))
    named = [span for span in found if span.label != GENERIC_RULE]
    generic = [span for span in found if span.label == GENERIC_RULE]
    return replace_spans(text, [*named, *url_spans(text), *generic])
