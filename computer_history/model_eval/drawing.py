from __future__ import annotations

import random
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path

from computer_history.classify import (
    CapturedText,
    ModelClient,
    WindowActivity,
    captured_text,
    observe_windows,
)
from computer_history.failures import CommandFailed
from computer_history.model_eval.review import (
    Queue,
    label_session,
    session_path,
    write_real_windows,
    write_session,
)
from computer_history.model_eval.runner import ModelRun, run_model
from computer_history.model_eval.window_files import (
    LabelledWindow,
    WindowFile,
    WindowLabel,
    WindowSet,
    WindowSource,
    eval_folder,
)
from computer_history.store.classification import (
    CLASSIFICATION_WINDOW,
    active_work_types,
    listed_projects,
)

PRELABEL_MODEL = "anthropic/claude-opus-5.5"
REAL_DOMAIN = "real"


class DrawRefused(CommandFailed):
    """Real windows that can't be drawn as asked."""


@dataclass(frozen=True)
class DrawnQueue:
    """A new label queue: how many windows it holds, the pre-labelling run and how many
    pre-labels were planted wrong."""

    windows: int
    run: ModelRun
    planted: int
    path: Path


def draw_label_queue(
    conn: sqlite3.Connection,
    client: ModelClient,
    *,
    days: Sequence[date],
    count: int,
    hidden: frozenset[str],
    seed: int,
    text_budget: int,
    clock: Callable[[], float],
    replace_saved: bool,
) -> DrawnQueue:
    """Draw real windows, pre-label them and save them as the label queue."""
    path = session_path(Queue.LABEL)
    if path.exists() and not replace_saved:
        raise DrawRefused(
            f"{path} already holds a label queue; pass --force to draw again and drop its labels"
        )
    window_set = draw_windows(conn, days, count=count, hidden=hidden, seed=seed)
    labels, run = prelabel(window_set, client, text_budget=text_budget, clock=clock)
    session = label_session(window_set, labels, seed=seed)
    write_session(session)
    write_real_windows(session)
    planted = sum(item.planted for item in session.items)
    return DrawnQueue(len(window_set.windows), run, planted, path)


def draw_windows(
    conn: sqlite3.Connection,
    days: Sequence[date],
    *,
    count: int,
    hidden: frozenset[str],
    seed: int,
) -> WindowSet:
    """Up to count of the local days' windows that need a model call, picked at random and kept
    in time order, with the database's projects and work types."""
    projects = tuple(listed_projects(conn))
    if unknown := sorted(hidden - {p.name for p in projects}):
        raise DrawRefused(f"no project named {', '.join(unknown)} to hide")
    starts = [start for day in sorted(set(days)) for start in _day_windows(day)]
    needing_a_call = [a for a in observe_windows(conn, starts) if a.outcome is None]
    if not needing_a_call:
        raise DrawRefused("no window on those days has activity to label")
    picked = sorted(
        random.Random(seed).sample(needing_a_call, min(count, len(needing_a_call))),
        key=lambda activity: activity.start,
    )
    captures = captured_text(conn, picked).by_window
    return WindowSet(
        domain=REAL_DOMAIN,
        brief="",
        projects=projects,
        hidden=hidden,
        work_types=tuple(active_work_types(conn)),
        windows=tuple(_unlabelled(a, captures.get(a.start, ())) for a in picked),
    )


def prelabel(
    window_set: WindowSet,
    client: ModelClient,
    *,
    text_budget: int,
    clock: Callable[[], float],
) -> tuple[Mapping[datetime, WindowLabel], ModelRun]:
    """Each window's suggested label from the pre-labelling model, shown every project, and the
    run that produced them."""
    shown_all = replace(window_set, hidden=frozenset())
    run = run_model(
        [WindowFile(eval_folder(), WindowSource.REAL, (shown_all,))],
        PRELABEL_MODEL,
        client,
        text_budget=text_budget,
        clock=clock,
    )
    labels = {
        answer.window.activity.start: WindowLabel(
            answer.project, answer.label.work_type if answer.label else None
        )
        for answer in run.answers
    }
    return labels, run


def _day_windows(day: date) -> list[datetime]:
    start = datetime.combine(day, time()).astimezone()
    end = datetime.combine(day + timedelta(days=1), time()).astimezone()
    windows: list[datetime] = []
    while start < end:
        windows.append(start)
        start += CLASSIFICATION_WINDOW
    return windows


def _unlabelled(activity: WindowActivity, captures: Sequence[CapturedText]) -> LabelledWindow:
    kept = tuple(capture for capture in captures if capture.text.strip())
    return LabelledWindow(activity, kept, WindowLabel(None, None), "")
