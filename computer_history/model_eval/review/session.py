from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

from computer_history.classify import window_key
from computer_history.failures import CommandFailed
from computer_history.model_eval.window_files import (
    LabelledWindow,
    WindowLabel,
    WindowSet,
    WindowSource,
    eval_folder,
    window_document,
    window_sets,
    write_window_file,
)
from computer_history.store import replace_atomically
from computer_history.store.classification import ListedProject, ProjectStatus

SESSION_KIND = "eval-review"
SESSION_FORMAT = 1
REVIEW_FOLDER_NAME = "review"
REAL_WINDOWS_NAME = "real_windows.json"


class Queue(Enum):
    LABEL = "label"
    AUDIT = "audit"
    COMPARE = "compare"


class AuditMark(Enum):
    OK = "ok"
    WRONG_LABEL = "wrong label"
    UNREALISTIC = "unrealistic"
    GIVES_IT_AWAY = "gives it away"


class SessionUnreadable(CommandFailed):
    """A review session file that can't be read back."""


class SessionChanged(CommandFailed):
    """A review session file another process rewrote since this one read it."""


@dataclass(frozen=True)
class Option:
    """One finalist's answer for a window in the compare queue."""

    model: str
    project: str | None
    work_type: str | None
    confidence: float | None
    summary: str | None
    problem: str | None


@dataclass(frozen=True)
class Item:
    """One window to review: the label shown with it, whether that label was planted wrong on
    purpose or the window repeats an earlier item, and the finalists' answers to compare."""

    set: int
    window: str
    shown: WindowLabel
    planted: bool = False
    reshow_of: int | None = None
    options: tuple[Option, ...] = ()


@dataclass(frozen=True)
class Answer:
    """What the reviewer has set for an item, and whether they accepted it yet."""

    project: str | None
    work_type: str | None
    mark: AuditMark | None = None
    pick: str | None = None
    unsure: bool = False
    note: str = ""
    accepted: bool = False
    at: datetime | None = None
    seconds: float = 0.0
    sitting: str = ""


@dataclass(frozen=True)
class Change:
    """One undo step: the position before it and each changed item's answer before it."""

    position: int
    before: tuple[tuple[int, Answer | None], ...]


@dataclass
class ReviewSession:
    """One queue's windows, the order they are shown in, the answers so far and the undo
    history, saved after every key."""

    queue: Queue
    path: Path
    sets: list[WindowSet]
    items: list[Item]
    order: list[int]
    answers: dict[int, Answer] = field(default_factory=dict[int, Answer])
    position: int = 0
    undo: list[Change] = field(default_factory=list[Change])
    source: str = ""
    saved_ns: int = 0

    def window(self, index: int) -> LabelledWindow:
        item = self.items[index]
        found = self.sets[item.set].windows
        return next(w for w in found if window_key(w.activity.start) == item.window)

    def current(self) -> int | None:
        return self.order[self.position] if self.position < len(self.order) else None

    def draft(self, index: int) -> Answer:
        """The item's answer so far, or the label shown with it when it has none."""
        shown = self.items[index].shown
        return self.answers.get(index) or Answer(shown.project, shown.work_type)

    def projects(self, set_index: int) -> list[str]:
        """The set's project names, then the new ones typed in this session."""
        names = [p.name for p in self.sets[set_index].projects]
        for index, answer in self.answers.items():
            new = answer.project
            if self.items[index].set == set_index and new is not None and new not in names:
                names.append(new)
        return names


def review_folder() -> Path:
    return eval_folder() / REVIEW_FOLDER_NAME


def session_path(queue: Queue, name: str = "") -> Path:
    """Where a queue's session is saved, under the name given when there is one."""
    return review_folder() / (f"{queue.value}-{name}.json" if name else f"{queue.value}.json")


def real_windows_path() -> Path:
    """The labelled-window file of real windows the reviewer has labelled, for the eval run."""
    return eval_folder() / REAL_WINDOWS_NAME


def write_session(session: ReviewSession) -> None:
    document = {
        "kind": SESSION_KIND,
        "format": SESSION_FORMAT,
        "queue": session.queue.value,
        "source": session.source,
        "windows": window_document(WindowSource.REAL, session.sets),
        "items": [_item_document(item) for item in session.items],
        "order": session.order,
        "position": session.position,
        "answers": {str(i): _answer_document(a) for i, a in sorted(session.answers.items())},
        "undo": [
            {
                "position": change.position,
                "before": [
                    [i, None if a is None else _answer_document(a)] for i, a in change.before
                ],
            }
            for change in session.undo
        ],
    }
    text = json.dumps(document, indent=1, ensure_ascii=False) + "\n"
    path = session.path
    if session.saved_ns and path.exists() and path.stat().st_mtime_ns != session.saved_ns:
        raise SessionChanged(f"{path} was rewritten by another command; restart the page")
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_atomically(path, lambda staged: staged.write_text(text, encoding="utf-8"))
    session.saved_ns = path.stat().st_mtime_ns


def write_real_windows(session: ReviewSession) -> None:
    """Replace the real labelled-window file with every window the reviewer accepted, labelled
    as they left it, leaving out planted labels accepted unchanged, with the projects they typed
    added to its set."""
    sets: list[WindowSet] = []
    for set_index, window_set in enumerate(session.sets):
        windows: list[LabelledWindow] = []
        for index, item in enumerate(session.items):
            answer = session.answers.get(index)
            if item.set != set_index or item.reshow_of is not None or not answer:
                continue
            label = WindowLabel(answer.project, answer.work_type)
            if answer.accepted and not (item.planted and label == item.shown):
                windows.append(replace(session.window(index), label=label))
        new = list(dict.fromkeys(w.label.project for w in windows if w.label.project))
        new = [name for name in new if name not in {p.name for p in window_set.projects}]
        projects = (*window_set.projects, *(_project(name, i) for i, name in enumerate(new)))
        sets.append(replace(window_set, projects=projects, windows=tuple(windows)))
    write_window_file(real_windows_path(), WindowSource.REAL, sets)


def _project(name: str, offset: int) -> ListedProject:
    return ListedProject(-1 - offset, name, None, ProjectStatus.CONFIRMED, False)


def read_session(path: Path) -> ReviewSession:
    try:
        document: Any = json.loads(path.read_text(encoding="utf-8"))
        if document["kind"] != SESSION_KIND or document["format"] != SESSION_FORMAT:
            raise ValueError(f'not a review session (kind "{SESSION_KIND}")')
        return ReviewSession(
            queue=Queue(document["queue"]),
            path=path,
            sets=list(window_sets(document["windows"])),
            items=[_item(item) for item in document["items"]],
            order=[int(i) for i in document["order"]],
            answers={int(i): _answer(a) for i, a in document["answers"].items()},
            position=int(document["position"]),
            undo=[
                Change(
                    int(change["position"]),
                    tuple((int(i), None if a is None else _answer(a)) for i, a in change["before"]),
                )
                for change in document["undo"]
            ],
            source=str(document["source"]),
            saved_ns=path.stat().st_mtime_ns,
        )
    except (OSError, ValueError, KeyError, TypeError, CommandFailed) as exc:
        raise SessionUnreadable(f"could not read the review session {path}: {exc}") from None


def _item_document(item: Item) -> dict[str, object]:
    return {
        "set": item.set,
        "window": item.window,
        "shown": {"project": item.shown.project, "work_type": item.shown.work_type},
        "planted": item.planted,
        "reshow_of": item.reshow_of,
        "options": [
            {
                "model": o.model,
                "project": o.project,
                "work_type": o.work_type,
                "confidence": o.confidence,
                "summary": o.summary,
                "problem": o.problem,
            }
            for o in item.options
        ],
    }


def _item(found: Any) -> Item:
    return Item(
        set=int(found["set"]),
        window=str(found["window"]),
        shown=WindowLabel(found["shown"]["project"], found["shown"]["work_type"]),
        planted=bool(found["planted"]),
        reshow_of=found["reshow_of"],
        options=tuple(
            Option(
                str(o["model"]),
                o["project"],
                o["work_type"],
                o["confidence"],
                o["summary"],
                o["problem"],
            )
            for o in found["options"]
        ),
    )


def _answer_document(answer: Answer) -> dict[str, object]:
    return {
        "project": answer.project,
        "work_type": answer.work_type,
        "mark": answer.mark.value if answer.mark else None,
        "pick": answer.pick,
        "unsure": answer.unsure,
        "note": answer.note,
        "accepted": answer.accepted,
        "at": answer.at.isoformat() if answer.at else None,
        "seconds": answer.seconds,
        "sitting": answer.sitting,
    }


def _answer(found: Any) -> Answer:
    return Answer(
        project=found["project"],
        work_type=found["work_type"],
        mark=AuditMark(found["mark"]) if found["mark"] else None,
        pick=found["pick"],
        unsure=bool(found["unsure"]),
        note=str(found["note"]),
        accepted=bool(found["accepted"]),
        at=datetime.fromisoformat(found["at"]) if found["at"] else None,
        seconds=float(found["seconds"]),
        sitting=str(found["sitting"]),
    )
