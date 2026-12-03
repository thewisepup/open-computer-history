from __future__ import annotations

import json
import re
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, TypeVar

from computer_history.classify import (
    CHARS_PER_TOKEN,
    HANDLE_PREFIX,
    NAME_PUNCTUATION,
    NEW_PROJECT,
    NO_PROJECT,
    NO_WORK_TYPE,
    ModelClient,
    ModelReply,
    ModelRequest,
    Usage,
)
from computer_history.store import CLASSIFICATION_WINDOW, to_utc
from computer_history.synthetic.timeline import Stretch, Timeline
from computer_history.text import match_key

COST_PER_WINDOW_USD = 0.00001
COMPLETION_TOKENS_PER_WINDOW = 60
NO_APP_SUMMARY = "Nothing in front"

_NAME_PARTS = re.compile(r"[-_ ]+")
_HANDLED = re.compile(rf"^- ({re.escape(HANDLE_PREFIX)}\d+) \(([^)]*)\)", re.MULTILINE)
_REFUSED = re.compile(rf"[^\w {re.escape(NAME_PUNCTUATION)}]|_")

Key = TypeVar("Key")


@dataclass(frozen=True)
class WindowAnswer:
    """What a model that saw the truth would label a window: its main project and work type, how
    much of the window the project held, and its main app."""

    project: str | None
    work_type: str | None
    confidence: float
    app: str | None

    @property
    def summary(self) -> str:
        return NO_APP_SUMMARY if self.app is None else f"Using {self.app}"

    @property
    def tags(self) -> tuple[str, ...]:
        found = [tag for tag in (self.app, self.work_type) if tag is not None]
        return tuple(dict.fromkeys(tag.lower() for tag in found))


def window_answer(stretches: Sequence[Stretch], start: datetime) -> WindowAnswer:
    """The answer key's label for the window starting at the instant: the time the user was at
    the Mac decides, else the time any app was in front."""
    end = start + CLASSIFICATION_WINDOW
    pieces = [
        (s, min(s.end, end) - max(s.start, start))
        for s in _overlapping(stretches, start, end)
        if s.active
    ]
    attended = [(s, length) for s, length in pieces if not s.afk] or pieces
    if not attended:
        return WindowAnswer(None, None, 1.0, None)
    total = sum((length for _, length in attended), timedelta())
    project, held = _main((s.project, length) for s, length in attended)
    work_type, _ = _main((s.work_type, length) for s, length in attended)
    app, _ = _main((s.app, length) for s, length in attended)
    return WindowAnswer(project, work_type, round(held / total, 2), app)


def spelled(name: str, start: datetime) -> str:
    """The project's name as the answer key writes it: refused characters turned to spaces, and in
    title case on every other window."""
    written = " ".join(_REFUSED.sub(" ", name).split())
    if (start - start.replace(hour=0, minute=0, second=0)) // CLASSIFICATION_WINDOW % 2 == 0:
        return written
    return " ".join(part.capitalize() for part in _NAME_PARTS.split(written) if part)


@dataclass(frozen=True)
class AskedWindows:
    """What one request asks for: its windows, the projects and work types its list offers, each
    project a label may name by match key, and each proposed project's name by its handle."""

    windows: tuple[str, ...]
    projects: tuple[str, ...]
    work_types: frozenset[str]
    choices: Mapping[str, str]
    handles: Mapping[str, str]


def asked_windows(request: ModelRequest) -> AskedWindows:
    """The windows, work types and projects the request's reply schema and project list offer."""
    schema: Any = request.schema
    properties = schema["properties"]["labels"]["items"]["properties"]
    listed: list[str] = list(properties["project"]["enum"])
    handles = {
        handle: name
        for message in request.messages
        for handle, name in _HANDLED.findall(message.content)
        if handle in listed
    }
    projects = tuple(choice for choice in listed if choice not in (NEW_PROJECT, NO_PROJECT))
    choices = {
        match_key(choice): choice for choice in projects if not choice.startswith(HANDLE_PREFIX)
    }
    for handle, name in handles.items():
        choices.setdefault(match_key(name), handle)
    return AskedWindows(
        tuple(properties["window"]["enum"]),
        projects,
        frozenset(properties.get("work_type", {}).get("enum", ())),
        choices,
        handles,
    )


def labels_reply(request: ModelRequest, labels: Sequence[Mapping[str, object]]) -> ModelReply:
    """The labels as one reply, with the usage a cheap model would report for them."""
    prompt_chars = sum(len(message.content) for message in request.messages)
    usage = Usage(
        prompt_chars // CHARS_PER_TOKEN,
        COMPLETION_TOKENS_PER_WINDOW * len(labels),
        COST_PER_WINDOW_USD * len(labels),
    )
    return ModelReply(json.dumps({"labels": list(labels)}), usage, False)


def project_label(
    window: str, project: str | None, description: str | None, asked: AskedWindows
) -> dict[str, object]:
    """A label's project fields for a project name: the request's own word for it when listed,
    else a proposal under that name."""
    if project is None:
        return {"window": window, "project": NO_PROJECT, "new_project": None}
    listed = asked.choices.get(match_key(project))
    if listed is not None:
        return {"window": window, "project": listed, "new_project": None}
    proposal = {"name": project, "description": description or ""}
    return {"window": window, "project": NEW_PROJECT, "new_project": proposal}


class AnswerKeyModel(ModelClient):
    """Labels every window it is asked about from the timeline's truth, naming a project from the
    request's list when its match key is listed and proposing it otherwise."""

    def __init__(self, timeline: Timeline) -> None:
        self._stretches = timeline.stretches
        self.answered = 0

    def complete(self, request: ModelRequest) -> ModelReply:
        asked = asked_windows(request)
        return labels_reply(request, [self.label(window, asked) for window in asked.windows])

    def label(self, window: str, asked: AskedWindows) -> dict[str, object]:
        """The answer key's label for one asked window."""
        start = to_utc(window)
        answer = window_answer(self._stretches, start)
        self.answered += 1
        name = None if answer.project is None else spelled(answer.project, start)
        description = None if answer.project is None else f"Work on {answer.project}"
        label = project_label(window, name, description, asked)
        label.update(confidence=answer.confidence, summary=answer.summary, tags=list(answer.tags))
        if asked.work_types:
            label["work_type"] = (
                answer.work_type if answer.work_type in asked.work_types else NO_WORK_TYPE
            )
        return label


def _overlapping(stretches: Sequence[Stretch], start: datetime, end: datetime) -> list[Stretch]:
    first = max(0, bisect_right(stretches, start, key=lambda s: s.start) - 1)
    found: list[Stretch] = []
    for stretch in stretches[first:]:
        if stretch.start >= end:
            break
        if stretch.end > start:
            found.append(stretch)
    return found


def _main(weighted: Iterable[tuple[Key, timedelta]]) -> tuple[Key, timedelta]:
    """The key holding the most time, the first seen on a tie, with its time."""
    totals: dict[Key, timedelta] = {}
    for key, length in weighted:
        totals[key] = totals.get(key, timedelta()) + length
    key = max(totals, key=lambda k: totals[k])
    return key, totals[key]
