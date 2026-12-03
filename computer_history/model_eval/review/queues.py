from __future__ import annotations

import random
from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta

from computer_history.classify import window_key
from computer_history.failures import CommandFailed
from computer_history.model_eval.results import SavedAnswer, SavedResults
from computer_history.model_eval.review.session import (
    Item,
    Option,
    Queue,
    ReviewSession,
    session_path,
)
from computer_history.model_eval.window_files import (
    WindowFile,
    WindowLabel,
    WindowSet,
    read_window_files,
)

PLANTED_SHARE = 0.05
RESHOWN_WINDOWS = 10
RESHOW_AFTER = timedelta(days=1)


class CompareRefused(CommandFailed):
    """Finalists that can't be compared from the results file."""


def label_session(
    window_set: WindowSet, prelabels: Mapping[datetime, WindowLabel], *, seed: int
) -> ReviewSession:
    """The label queue over drawn real windows in time order, each shown with its pre-label,
    about one in twenty of them planted with a wrong one."""
    items = [
        Item(
            0,
            window_key(w.activity.start),
            prelabels.get(w.activity.start, WindowLabel(None, None)),
        )
        for w in window_set.windows
    ]
    rng = random.Random(seed)
    plantable = [i for i, item in enumerate(items) if _wrong_labels(item.shown, window_set)]
    count = min(len(plantable), max(1, round(len(items) * PLANTED_SHARE)))
    for i in rng.sample(plantable, count):
        wrong = rng.choice(_wrong_labels(items[i].shown, window_set))
        items[i] = replace(items[i], shown=wrong, planted=True)
    return ReviewSession(
        Queue.LABEL, session_path(Queue.LABEL), [window_set], items, list(range(len(items)))
    )


def audit_session(file: WindowFile) -> ReviewSession:
    """The audit queue over the synthetic windows, each shown with the label it was written
    for."""
    items = [
        Item(set_index, window_key(w.activity.start), w.label)
        for set_index, window_set in enumerate(file.sets)
        for w in window_set.windows
    ]
    return ReviewSession(
        Queue.AUDIT,
        session_path(Queue.AUDIT),
        list(file.sets),
        items,
        list(range(len(items))),
        source=str(file.path),
    )


def compare_session(results: SavedResults, finalists: list[str], *, seed: int) -> ReviewSession:
    """The compare queue: every window the finalists answered differently, their answers in a
    shuffled order beside the label."""
    models = {m.model: m for m in results.models}
    if missing := [name for name in finalists if name not in models]:
        raise CompareRefused(f"{results.path} has no answers from {', '.join(missing)}")
    if len(finalists) < 2:
        raise CompareRefused(f"fewer than two finalists to compare in {results.path}")
    sets = [s for file in read_window_files(list(results.files)) for s in file.sets]
    where = {
        (window_set.domain, window_key(w.activity.start)): (i, w.label)
        for i, window_set in enumerate(sets)
        for w in window_set.windows
    }
    answers = [{(a.domain, a.window): a for a in models[name].answers} for name in finalists]
    rng = random.Random(seed)
    items: list[Item] = []
    for key, (set_index, label) in where.items():
        found = [
            (name, by_window[key])
            for name, by_window in zip(finalists, answers, strict=True)
            if key in by_window
        ]
        if len(found) < len(finalists) or len({_said(a) for _, a in found}) == 1:
            continue
        options = [_option(name, answer) for name, answer in found]
        rng.shuffle(options)
        items.append(Item(set_index, key[1], label, options=tuple(options)))
    return ReviewSession(
        Queue.COMPARE,
        session_path(Queue.COMPARE, results.path.stem),
        sets,
        items,
        list(range(len(items))),
        source=str(results.path),
    )


def add_reshows(session: ReviewSession, *, now: datetime, seed: int) -> int:
    """Mix windows labelled at least a day ago back into what is left of the label queue, up to
    ten in all, and return how many were added."""
    if session.queue is not Queue.LABEL:
        return 0
    reshown = {item.reshow_of for item in session.items if item.reshow_of is not None}
    wanted = RESHOWN_WINDOWS - len(reshown)
    candidates = [
        i
        for i, item in enumerate(session.items)
        if not item.planted
        and item.reshow_of is None
        and i not in reshown
        and (answer := session.answers.get(i)) is not None
        and answer.accepted
        and answer.at is not None
        and now - answer.at >= RESHOW_AFTER
    ]
    if wanted <= 0 or not candidates:
        return 0
    picked = random.Random(seed).sample(candidates, min(wanted, len(candidates)))
    added: list[int] = []
    for original in picked:
        session.items.append(replace(session.items[original], reshow_of=original))
        added.append(len(session.items) - 1)
    tail = session.order[session.position :]
    step = len(tail) / (len(added) + 1)
    slots = [int(step * (k + 1)) for k in range(len(added))]
    for slot, index in reversed(list(zip(slots, added, strict=True))):
        tail.insert(slot, index)
    session.order[session.position :] = tail
    return len(added)


def _wrong_labels(shown: WindowLabel, window_set: WindowSet) -> list[WindowLabel]:
    """Labels to plant in place of the shown one: another project, or another work type when
    there is no other project."""
    projects = [p.name for p in window_set.projects if p.name != shown.project]
    if projects:
        return [WindowLabel(name, shown.work_type) for name in projects]
    types = [w.name for w in window_set.work_types if w.name != shown.work_type]
    return [WindowLabel(shown.project, name) for name in types]


def _said(answer: SavedAnswer) -> tuple[str | None, str | None, str | None]:
    return answer.project or answer.new_project, answer.work_type, answer.problem


def _option(model: str, answer: SavedAnswer) -> Option:
    return Option(
        model,
        answer.project or answer.new_project,
        answer.work_type,
        answer.confidence,
        answer.summary,
        answer.problem,
    )
