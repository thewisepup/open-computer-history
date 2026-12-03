from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import cast

from computer_history.text import clean_text, strip_invisible

NO_PROJECT = "none"
NO_WORK_TYPE = "none"
MAX_TAGS = 8
MAX_TAG_LENGTH = 32
MAX_SUMMARY_LENGTH = 120


class Rejection(Enum):
    CUT_OFF = "cut-off"
    NOT_JSON = "not-json"
    WRONG_SHAPE = "wrong-shape"
    UNKNOWN_WINDOW = "unknown-window"
    DUPLICATE_WINDOW = "duplicate-window"
    MISSING_WINDOW = "missing-window"
    UNLISTED_PROJECT = "unlisted-project"
    BAD_CONFIDENCE = "bad-confidence"
    EMPTY_SUMMARY = "empty-summary"


class InvalidReply(Exception):
    """A malformed reply, so none of its labels are written."""

    def __init__(self, rejection: Rejection) -> None:
        super().__init__(rejection.value)
        self.rejection = rejection


@dataclass(frozen=True)
class ParsedLabel:
    """One window's validated answer, its project and work type by name and None for none."""

    project: str | None
    work_type: str | None
    confidence: float
    summary: str
    tags: tuple[str, ...]


def reply_schema(
    windows: Sequence[str], projects: Sequence[str], work_types: Sequence[str]
) -> dict[str, object]:
    """The strict JSON schema of a reply: one label per window, its project and work type from the
    lists, the work type left out when there are none."""
    properties: dict[str, object] = {
        "window": {"type": "string", "enum": list(windows)},
        "project": {"type": "string", "enum": [*projects, NO_PROJECT]},
        "confidence": {"type": "number"},
        "summary": {"type": "string"},
        "tags": {"type": "array", "items": {"type": "string"}},
    }
    if work_types:
        properties["work_type"] = {"type": "string", "enum": [*work_types, NO_WORK_TYPE]}
    label = {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {"labels": {"type": "array", "items": label}},
        "required": ["labels"],
        "additionalProperties": False,
    }


def parse_labels(
    text: str,
    *,
    cut_off: bool,
    windows: Sequence[str],
    projects: Sequence[str],
    work_types: Sequence[str],
) -> dict[str, ParsedLabel | Rejection]:
    """Each window's label from the reply, or why that window has none: missing, repeated, or a
    label that breaks the rules. Raises InvalidReply when the reply is malformed: cut off, not
    JSON, the wrong shape, or naming a window outside the batch."""
    if cut_off:
        raise InvalidReply(Rejection.CUT_OFF)
    try:
        found: object = json.loads(text)
    except ValueError:
        raise InvalidReply(Rejection.NOT_JSON) from None
    labels = _object(found).get("labels")
    if not isinstance(labels, list):
        raise InvalidReply(Rejection.WRONG_SHAPE)
    answers: dict[str, list[Mapping[str, object]]] = {window: [] for window in windows}
    for item in cast(list[object], labels):
        label = _object(item)
        window = label.get("window")
        if not isinstance(window, str) or window not in answers:
            raise InvalidReply(Rejection.UNKNOWN_WINDOW)
        answers[window].append(label)
    return {window: _answer(given, projects, work_types) for window, given in answers.items()}


def _answer(
    labels: Sequence[Mapping[str, object]], projects: Sequence[str], work_types: Sequence[str]
) -> ParsedLabel | Rejection:
    if not labels:
        return Rejection.MISSING_WINDOW
    if len(labels) > 1:
        return Rejection.DUPLICATE_WINDOW
    return _label(labels[0], projects, work_types)


def _label(
    label: Mapping[str, object], projects: Sequence[str], work_types: Sequence[str]
) -> ParsedLabel | Rejection:
    project = label.get("project")
    if not isinstance(project, str) or project not in (*projects, NO_PROJECT):
        return Rejection.UNLISTED_PROJECT
    confidence = label.get("confidence")
    if (
        isinstance(confidence, bool)
        or not isinstance(confidence, int | float)
        or not math.isfinite(confidence)
        or not 0 <= confidence <= 1
    ):
        return Rejection.BAD_CONFIDENCE
    summary = _line(label.get("summary"), MAX_SUMMARY_LENGTH)
    if not summary:
        return Rejection.EMPTY_SUMMARY
    tags = _tags(label.get("tags"))
    if tags is None:
        return Rejection.WRONG_SHAPE
    work_type = label.get("work_type")
    return ParsedLabel(
        None if project == NO_PROJECT else project,
        work_type if isinstance(work_type, str) and work_type in work_types else None,
        float(confidence),
        summary,
        tags,
    )


def _tags(value: object) -> tuple[str, ...] | None:
    if not isinstance(value, list):
        return None
    tags: list[str] = []
    for item in cast(list[object], value):
        tag = _line(item, MAX_TAG_LENGTH).lower()
        if tag and tag not in tags:
            tags.append(tag)
    return tuple(tags[:MAX_TAGS])


def _line(value: object, limit: int) -> str:
    """The text as one line without invisible characters, cut at the limit."""
    text = value if isinstance(value, str) else ""
    return (clean_text(strip_invisible(text), limit) or "").rstrip()


def _object(value: object) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise InvalidReply(Rejection.WRONG_SHAPE)
    return cast(Mapping[str, object], value)
