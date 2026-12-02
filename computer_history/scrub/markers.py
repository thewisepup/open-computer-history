from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple


class Span(NamedTuple):
    """Where a secret sits in a text, and the label its typed marker carries."""

    start: int
    end: int
    label: str


def marker(label: str) -> str:
    return f"[secret:{label}]"


def replace_spans(text: str, spans: Iterable[Span]) -> str:
    """The text with each secret replaced by its typed marker, the earliest then longest span
    winning where spans overlap.
    """
    pieces: list[str] = []
    position = 0
    for span in sorted(spans, key=lambda found: (found.start, found.start - found.end)):
        if span.start < position:
            continue
        pieces += [text[position : span.start], marker(span.label)]
        position = span.end
    if not pieces:
        return text
    pieces.append(text[position:])
    return "".join(pieces)
