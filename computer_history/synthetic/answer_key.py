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


class AnswerKeyModel(ModelClient):
    """Labels every window it is asked about from the timeline's truth, naming a project from the
    request's list when its match key is listed and proposing it otherwise."""

    def __init__(self, timeline: Timeline) -> None:
        self._stretches = timeline.stretches
        self.answered = 0

    def complete(self, request: ModelRequest) -> ModelReply:
        schema: Any = request.schema
        properties = schema["properties"]["labels"]["items"]["properties"]
        windows: list[str] = list(properties["window"]["enum"])
        work_types = set(properties.get("work_type", {}).get("enum", ()))
        choices = _choices(request, properties["project"]["enum"])
        labels = [self._label(window, choices, work_types) for window in windows]
        self.answered += len(windows)
        prompt_chars = sum(len(message.content) for message in request.messages)
        usage = Usage(
            prompt_chars // CHARS_PER_TOKEN,
            COMPLETION_TOKENS_PER_WINDOW * len(windows),
            COST_PER_WINDOW_USD * len(windows),
        )
        return ModelReply(json.dumps({"labels": labels}), usage, False)

    def _label(
        self, window: str, choices: Mapping[str, str], work_types: set[str]
    ) -> dict[str, object]:
        start = to_utc(window)
        answer = window_answer(self._stretches, start)
        project, new_project = NO_PROJECT, None
        if answer.project is not None:
            name = spelled(answer.project, start)
            listed = choices.get(match_key(name))
            if listed is not None:
                project = listed
            else:
                project = NEW_PROJECT
                new_project = {"name": name, "description": f"Work on {answer.project}"}
        label: dict[str, object] = {
            "window": window,
            "project": project,
            "new_project": new_project,
            "confidence": answer.confidence,
            "summary": answer.summary,
            "tags": list(answer.tags),
        }
        if work_types:
            label["work_type"] = (
                answer.work_type if answer.work_type in work_types else NO_WORK_TYPE
            )
        return label


def _choices(request: ModelRequest, listed: Sequence[str]) -> dict[str, str]:
    """Each project the reply may name, by match key: a listed name as itself, and a proposed
    project's handle by the name the request's project list gives it."""
    choices = {
        match_key(choice): choice
        for choice in listed
        if choice not in (NEW_PROJECT, NO_PROJECT) and not choice.startswith(HANDLE_PREFIX)
    }
    handles = {choice for choice in listed if choice.startswith(HANDLE_PREFIX)}
    for message in request.messages:
        for handle, name in _HANDLED.findall(message.content):
            if handle in handles:
                choices.setdefault(match_key(name), handle)
    return choices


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
