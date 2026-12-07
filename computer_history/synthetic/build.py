from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

from computer_history.classify import (
    DAILY_CAP,
    DEFAULT_TEXT_BUDGET,
    MONTHLY_CAP,
    ModelClient,
    SourceHealth,
    SpendCap,
    add_new_work_types,
    classify_once,
)
from computer_history.failures import CommandFailed
from computer_history.sources import plan_all_backfills, poll, run_backfill
from computer_history.store import DATABASE_NAME, connect, content_digest, sidecars
from computer_history.store.classification import CLASSIFICATION_WINDOW
from computer_history.synthetic.activitywatch import ActivityWatchRenderer
from computer_history.synthetic.generate import DatasetInputs, generate_timeline
from computer_history.synthetic.manifest import Manifest, true_answers
from computer_history.synthetic.recordings import RecordedLabel, dataset_recording
from computer_history.synthetic.renderer import Feed, RenderedSource, Renderer
from computer_history.synthetic.replay import ReplayModel
from computer_history.synthetic.runs import RunReason, finished_at, scheduled_runs, work_types
from computer_history.synthetic.seeds import part_random
from computer_history.synthetic.spool import INGEST_FOLDER, SpoolRenderer
from computer_history.synthetic.timeline import Timeline

RENDERERS: tuple[Renderer, ...] = (ActivityWatchRenderer(), SpoolRenderer())
UNCAPPED = SpendCap(DAILY_CAP.default, MONTHLY_CAP.default)
CAPPED = SpendCap(0.0, MONTHLY_CAP.default)
MANIFEST_NAME = "manifest.json"


class BuildFailed(CommandFailed, RuntimeError):
    pass


class DatasetModel(ModelClient, Protocol):
    """The model a build classifies through, saying how it answered once the runs are done."""

    @property
    def replayed(self) -> int: ...

    @property
    def answered_from_key(self) -> int: ...

    def labels(self) -> Mapping[datetime, RecordedLabel]:
        """The recorded label of each window it answered from a recording."""
        ...


@dataclass(frozen=True)
class Dataset:
    db_path: Path
    manifest_path: Path
    timeline: Timeline
    rendered: Mapping[str, RenderedSource]
    feeds: tuple[Feed, ...]
    manifest: Manifest
    now: datetime
    classify_runs: ClassifyRuns


def build_dataset(inputs: DatasetInputs, folder: Path) -> Dataset:
    """Generate, render and ingest the dataset into a new database in the folder, with its
    manifest, replaying the dataset's recorded model replies.
    """
    timeline = generate_timeline(inputs)
    model = ReplayModel(timeline, dataset_recording(inputs))
    return build_timeline(timeline, folder, seed=inputs.seed, inputs=inputs, model=model)


def build_timeline(
    timeline: Timeline,
    folder: Path,
    *,
    seed: int,
    inputs: DatasetInputs | None = None,
    model: DatasetModel | None = None,
) -> Dataset:
    folder.mkdir(parents=True, exist_ok=True)
    db_path, manifest_path = folder / DATABASE_NAME, folder / MANIFEST_NAME
    if db_path.exists():
        raise FileExistsError(f"{db_path} already exists")
    rendered = render_sources(timeline, seed)
    feeds = {name: source.feed(folder) for name, source in rendered.items()}
    now = finished_at(timeline)
    model = ReplayModel(timeline, None) if model is None else model
    try:
        conn = connect(db_path)
        try:
            classify_runs = _ingest_and_classify(
                conn, timeline, feeds, folder / INGEST_FOLDER, now, model
            )
            digest = content_digest(conn)
        finally:
            conn.close()
        manifest = true_answers(
            inputs,
            timeline,
            rendered.values(),
            digest,
            recorded=model.labels(),
            replayed=classify_runs.replayed,
            answered_from_key=classify_runs.answered_from_key,
        )
        manifest_path.write_text(manifest.to_json(), encoding="utf-8")
    except BaseException:
        for leftover in (db_path, manifest_path, *sidecars(db_path)):
            leftover.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(folder / INGEST_FOLDER, ignore_errors=True)
    return Dataset(
        db_path,
        manifest_path,
        timeline,
        rendered,
        tuple(feeds.values()),
        manifest,
        now,
        classify_runs,
    )


@dataclass(frozen=True)
class ClassifyRuns:
    """How many windows the dataset's classification runs replayed from a recording and how many
    the answer key labelled, and the notifications the runs showed."""

    replayed: int
    answered_from_key: int
    notifications: tuple[str, ...]


class _Notifications:
    def __init__(self) -> None:
        self.shown: list[str] = []

    def notify(self, message: str) -> None:
        self.shown.append(message)


def _ingest_and_classify(
    conn: sqlite3.Connection,
    timeline: Timeline,
    feeds: Mapping[str, Feed],
    spool: Path,
    now: datetime,
    model: DatasetModel,
) -> ClassifyRuns:
    """Add the timeline's work types, then ingest each source as far as each scheduled run had
    read it and run it, with a horizon reaching back over the whole timeline."""
    added = work_types(timeline)
    if added:
        add_new_work_types(conn, added, now=timeline.start)
    notifier = _Notifications()
    read: dict[str, datetime] = {}
    horizon = now - timeline.start + CLASSIFICATION_WINDOW
    for run in scheduled_runs(timeline):
        final = run.reason is RunReason.FINAL
        for name, feed in feeds.items():
            until = run.spool_read if name == SpoolRenderer.name else run.activitywatch_read
            if until > read.get(name, timeline.start):
                feed.show(None if final else until)
                if name not in read and feed.history is not None:
                    backfill_feeds(conn, [feed], start=timeline.start, now=until)
                poll_feeds(conn, [feed], now=until)
                read[name] = until
            feed.show(None if final else run.at)
        health = SourceHealth(
            spool,
            agent_dead_since=run.agent_dead_since,
            activitywatch_down=run.activitywatch_down,
        )
        cap = CAPPED if run.capped else UNCAPPED
        classify_once(
            conn,
            model,
            notifier,
            now=run.at,
            health=health,
            horizon=horizon,
            cap=cap,
            text_budget=DEFAULT_TEXT_BUDGET,
        )
    return ClassifyRuns(model.replayed, model.answered_from_key, tuple(notifier.shown))


def render_sources(timeline: Timeline, seed: int) -> dict[str, RenderedSource]:
    return {
        renderer.name: renderer.render(timeline, part_random(seed, renderer.name))
        for renderer in RENDERERS
    }


def backfill_feeds(
    conn: sqlite3.Connection, feeds: Sequence[Feed], *, start: datetime, now: datetime
) -> int:
    inserted = 0
    for feed in feeds:
        if feed.history is None:
            continue
        planning = plan_all_backfills(conn, feed.history, now=now, start=start)
        if planning.failure is not None:
            raise BuildFailed(f"planning the backfill failed: {planning.failure.error}")
        run = run_backfill(conn, feed.history, planning.plans, clock=lambda: now)
        if not run.ok:
            raise BuildFailed(f"the backfill failed: {run.failure}")
        inserted += sum(result.inserted for result in run.results)
    return inserted


def poll_feeds(conn: sqlite3.Connection, feeds: Sequence[Feed], *, now: datetime) -> int:
    summary = poll(conn, [feed.source for feed in feeds], now=now)
    if not summary.ok:
        cause = next((f.exc for f in summary.failures if f.exc is not None), None)
        raise BuildFailed(f"polling failed: {summary.failures}") from cause
    return sum(outcome.inserted for outcome in summary.outcomes.values())
