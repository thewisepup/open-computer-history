from __future__ import annotations

from collections.abc import Iterable
from enum import IntEnum
from typing import NamedTuple


class Priority(IntEnum):
    """Which rule's label a marker carries when spans from several rules overlap."""

    NAMED = 0
    URL = 1
    GENERIC = 2


class Span(NamedTuple):
    """Where a secret sits in a text, and the label its typed marker carries."""

    start: int
    end: int
    label: str
    priority: Priority


def marker(label: str) -> str:
    return f"[secret:{label}]"


def replace_spans(text: str, spans: Iterable[Span]) -> str:
    """The text with each run of overlapping spans replaced by one typed marker."""
    groups: list[list[Span]] = []
    end = -1
    for span in sorted(spans):
        if span.start >= end:
            groups.append([])
        groups[-1].append(span)
        end = max(end, span.end)
    if not groups:
        return text
    pieces: list[str] = []
    position = 0
    for group in groups:
        winner = min(group, key=lambda s: (s.priority, s.start - s.end, s.start))
        pieces += [text[position : group[0].start], marker(winner.label)]
        position = max(s.end for s in group)
    pieces.append(text[position:])
    return "".join(pieces)
