from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum

from computer_history.model_eval.review.session import (
    Answer,
    AuditMark,
    Change,
    Queue,
    ReviewSession,
)

UNDO_STEPS = 200


class Action(Enum):
    ACCEPT = "accept"
    ACCEPT_RUN = "accept-run"
    STEP = "step"
    SET = "set"
    PREVIOUS = "previous"
    UNDO = "undo"
    UNSURE = "unsure"
    MARK = "mark"
    NOTE = "note"
    GO = "go"


class Field(Enum):
    PROJECT = "project"
    WORK_TYPE = "work_type"


class KeyRefused(Exception):
    """A key the current window can't take, with the reason to show."""


@dataclass(frozen=True)
class Key:
    """One key press or click: what it does, to which field, by how much or to what value."""

    action: Action
    field: Field | None = None
    delta: int = 0
    value: str | None = None
    number: int = 0


@dataclass(frozen=True)
class Moment:
    """When an accept happened, the seconds the window was on screen, and the sitting it
    belongs to."""

    at: datetime
    seconds: float
    sitting: str


def apply_key(session: ReviewSession, key: Key, moment: Moment) -> None:
    """Change the session as the key asks, keeping the step for undo."""
    if key.action is Action.UNDO:
        _undo(session)
        return
    if key.action is Action.GO:
        session.position = max(0, min(key.number, len(session.order)))
        return
    index = session.current()
    if index is None:
        raise KeyRefused("every window in this queue is done")
    if key.action is Action.ACCEPT:
        _accept(session, [index], moment)
    elif key.action is Action.ACCEPT_RUN:
        _accept(session, run_of_alike(session), moment)
    else:
        changed = _edit(session, index, key)
        _record(session, [index])
        session.answers[index] = changed


def run_of_alike(session: ReviewSession) -> list[int]:
    """The current window and the unaccepted ones right after it that look the same: the same
    suggested label, front app and front title."""
    index = session.current()
    if index is None:
        return []
    if session.queue is Queue.COMPARE:
        return [index]
    look = _look(session, index)
    found = [index]
    for position in range(session.position + 1, len(session.order)):
        candidate = session.order[position]
        answer = session.answers.get(candidate)
        if (answer and answer.accepted) or _look(session, candidate) != look:
            break
        found.append(candidate)
    return found


def field_values(session: ReviewSession, index: int, field: Field) -> list[str | None]:
    """The values a field steps through, none first."""
    set_index = session.items[index].set
    if field is Field.PROJECT:
        return [None, *session.projects(set_index)]
    return [None, *(w.name for w in session.sets[set_index].work_types)]


def _accept(session: ReviewSession, indexes: list[int], moment: Moment) -> None:
    """Accept each window with the first one's project and work type."""
    _record(session, indexes)
    first = session.draft(indexes[0])
    for index in indexes:
        draft = replace(session.draft(index), project=first.project, work_type=first.work_type)
        session.answers[index] = replace(
            draft,
            mark=_mark(session, index, draft),
            accepted=True,
            at=moment.at,
            seconds=moment.seconds / len(indexes),
            sitting=moment.sitting,
        )
    session.position = min(session.position + len(indexes), len(session.order))


def _mark(session: ReviewSession, index: int, draft: Answer) -> AuditMark | None:
    if session.queue is not Queue.AUDIT or draft.mark is not None:
        return draft.mark
    shown = session.items[index].shown
    same = (draft.project, draft.work_type) == (shown.project, shown.work_type)
    return AuditMark.OK if same else AuditMark.WRONG_LABEL


def _edit(session: ReviewSession, index: int, key: Key) -> Answer:
    draft = session.draft(index)
    match key.action:
        case Action.STEP:
            field = _field(key)
            values = field_values(session, index, field)
            now = _value(draft, field)
            at = values.index(now) if now in values else 0
            return _with(draft, field, values[(at + key.delta) % len(values)])
        case Action.SET:
            field = _field(key)
            value = (key.value or "").strip() or None
            values = field_values(session, index, field)
            known = [v for v in values if v and value and v.casefold() == value.casefold()]
            if field is Field.WORK_TYPE and value is not None and not known:
                raise KeyRefused(f"no work type named {value!r}")
            return _with(draft, field, known[0] if known else value)
        case Action.PREVIOUS:
            field = _field(key)
            if session.position == 0:
                raise KeyRefused("no window before this one")
            value = _value(session.draft(session.order[session.position - 1]), field)
            if value not in field_values(session, index, field):
                raise KeyRefused(f"{value!r} is not a choice for this window")
            return _with(draft, field, value)
        case Action.UNSURE:
            return replace(draft, unsure=not draft.unsure)
        case Action.NOTE:
            return replace(draft, note=(key.value or "").strip())
        case Action.MARK:
            return _marked(session, index, draft, key.number)
        case _:
            raise KeyRefused(f"{key.action.value} is not an edit")


def _marked(session: ReviewSession, index: int, draft: Answer, number: int) -> Answer:
    if session.queue is Queue.AUDIT and 1 <= number <= len(AuditMark):
        return replace(draft, mark=list(AuditMark)[number - 1])
    options = session.items[index].options
    if session.queue is Queue.COMPARE and 1 <= number <= len(options):
        return replace(draft, pick=options[number - 1].model)
    raise KeyRefused(f"{number} marks nothing in the {session.queue.value} queue")


def _field(key: Key) -> Field:
    if key.field is None:
        raise KeyRefused(f"{key.action.value} needs a field")
    return key.field


def _value(answer: Answer, field: Field) -> str | None:
    return answer.project if field is Field.PROJECT else answer.work_type


def _with(answer: Answer, field: Field, value: str | None) -> Answer:
    if field is Field.PROJECT:
        return replace(answer, project=value)
    return replace(answer, work_type=value)


def _record(session: ReviewSession, indexes: list[int]) -> None:
    before = tuple((index, session.answers.get(index)) for index in indexes)
    session.undo.append(Change(session.position, before))
    del session.undo[:-UNDO_STEPS]


def _undo(session: ReviewSession) -> None:
    if not session.undo:
        raise KeyRefused("nothing to undo")
    change = session.undo.pop()
    for index, answer in change.before:
        if answer is None:
            session.answers.pop(index, None)
        else:
            session.answers[index] = answer
    session.position = change.position


def _look(session: ReviewSession, index: int) -> tuple[str | None, ...]:
    shown = session.items[index].shown
    apps = session.window(index).activity.apps
    app = apps[0].app if apps else None
    title = apps[0].titles[0][0] if apps and apps[0].titles else None
    return (shown.project, shown.work_type, app, title)
