from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import cast

from computer_history.text import clean_text, strip_invisible

NO_PROJECT = "none"
NEW_PROJECT = "new"
MIN_CONFIDENCE = 0.5
NO_WORK_TYPE = "none"
MAX_TAGS = 8
MAX_TAG_LENGTH = 32
MAX_SUMMARY_LENGTH = 120
MAX_DESCRIPTION_LENGTH = 100


class Rejection(Enum):
    CUT_OFF = "cut-off"
    NOT_JSON = "not-json"
    WRONG_SHAPE = "wrong-shape"
    NO_LABELS = "no-labels"
    UNKNOWN_WINDOW = "unknown-window"
    DUPLICATE_WINDOW = "duplicate-window"
    MISSING_WINDOW = "missing-window"
    UNLISTED_PROJECT = "unlisted-project"
    BAD_CONFIDENCE = "bad-confidence"
    EMPTY_SUMMARY = "empty-summary"
    EMPTY_PROJECT_NAME = "empty-project-name"


class InvalidReply(Exception):
    """A malformed reply, so none of its labels are written."""

    def __init__(self, rejection: Rejection) -> None:
        super().__init__(rejection.value)
        self.rejection = rejection


@dataclass(frozen=True)
class Proposal:
    """A new project the model named, its name as the model wrote it."""

    name: str
    description: str | None


@dataclass(frozen=True)
class ParsedLabel:
    """One window's validated answer, its project and work type by name and None for none, and
    the project it proposed in place of a listed one."""

    project: str | None
    work_type: str | None
    confidence: float
    summary: str
    tags: tuple[str, ...]
    proposal: Proposal | None = None


def reply_schema(
    windows: Sequence[str], projects: Sequence[str], work_types: Sequence[str]
) -> dict[str, object]:
    """The strict JSON schema of a reply: one label per window, its project from the list or a
    new one it names, its work type from the list, left out when there are none."""
    properties: dict[str, object] = {
        "window": {"type": "string", "enum": list(windows)},
        "project": {"type": "string", "enum": [*projects, NEW_PROJECT, NO_PROJECT]},
        "new_project": {
            "type": ["object", "null"],
            "properties": {"name": {"type": "string"}, "description": {"type": "string"}},
            "required": ["name", "description"],
            "additionalProperties": False,
        },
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
    """Each window's label from the reply or why it has none, raising InvalidReply for a
    malformed reply."""
    if cut_off:
        raise InvalidReply(Rejection.CUT_OFF)
    try:
        found: object = json.loads(text)
    except ValueError:
        raise InvalidReply(Rejection.NOT_JSON) from None
    labels = _object(found).get("labels")
    if not isinstance(labels, list):
        raise InvalidReply(Rejection.WRONG_SHAPE)
    if not labels:
        raise InvalidReply(Rejection.NO_LABELS)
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
    if not isinstance(project, str) or project not in (*projects, NEW_PROJECT, NO_PROJECT):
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
    proposal = _proposal(label.get("new_project")) if project == NEW_PROJECT else None
    if proposal is not None and not proposal.name.strip() and confidence >= MIN_CONFIDENCE:
        return Rejection.EMPTY_PROJECT_NAME
    work_type = label.get("work_type")
    return ParsedLabel(
        None if project in (NEW_PROJECT, NO_PROJECT) else project,
        work_type if isinstance(work_type, str) and work_type in work_types else None,
        float(confidence),
        summary,
        tags,
        proposal,
    )


def _proposal(value: object) -> Proposal:
    """The new project as the model gave it, an empty name when it gave none."""
    given: Mapping[str, object] = (
        cast(Mapping[str, object], value) if isinstance(value, dict) else {}
    )
    name = given.get("name")
    description = _line(given.get("description"), MAX_DESCRIPTION_LENGTH)
    return Proposal(name if isinstance(name, str) else "", description or None)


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
