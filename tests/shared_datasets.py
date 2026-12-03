"""Builds each synthetic dataset once per test run, for tests that only read it."""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pytest

from computer_history.synthetic import (
    RENDERERS,
    CachedDataset,
    DatasetInputs,
    Manifest,
    Timeline,
    cached_dataset,
    dataset_key,
    generate_timeline,
)
from computer_history.synthetic import build as synthetic_build
from computer_history.synthetic.build import render_sources
from computer_history.synthetic.cache import locked
from computer_history.synthetic.manifest import true_answers
from computer_history.synthetic.recordings import dataset_recording
from computer_history.synthetic.renderer import RenderedSource
from computer_history.synthetic.runs import finished_at

SharedDatasetLoader = Callable[[DatasetInputs], "SharedDataset"]


@dataclass(frozen=True)
class SharedDataset:
    entry: CachedDataset
    timeline: Timeline
    rendered: Mapping[str, RenderedSource]
    manifest: Manifest
    now: datetime

    @property
    def db_path(self) -> Path:
        return self.entry.db_path

    @property
    def manifest_path(self) -> Path:
        return self.entry.manifest_path


def shared_root(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.getbasetemp()
    run = base.parent if os.environ.get("PYTEST_XDIST_WORKER") else base
    return run / "shared-datasets"


def shared_dataset_loader(root: Path) -> SharedDatasetLoader:
    loaded: dict[DatasetInputs, SharedDataset | Exception] = {}

    def load(inputs: DatasetInputs) -> SharedDataset:
        assert synthetic_build.RENDERERS is RENDERERS, "a patched renderer would poison the cache"
        if inputs not in loaded:
            try:
                loaded[inputs] = _load(inputs, _built(root, inputs))
            except Exception as failed:
                loaded[inputs] = failed
        found = loaded[inputs]
        if isinstance(found, Exception):
            raise found
        return found

    return load


def _built(root: Path, inputs: DatasetInputs) -> CachedDataset:
    """Workers asking for one dataset at once wait for a single build instead of racing."""
    root.mkdir(parents=True, exist_ok=True)
    lock = root / f".{dataset_key(inputs)}.lock"
    lock.touch()
    with locked(lock):
        return cached_dataset(inputs, root)


def _load(inputs: DatasetInputs, entry: CachedDataset) -> SharedDataset:
    timeline = generate_timeline(inputs)
    rendered = render_sources(timeline, inputs.seed)
    stored = entry.manifest_path.read_text(encoding="utf-8")
    fields = json.loads(stored)
    recording = dataset_recording(inputs)
    manifest = true_answers(
        inputs,
        timeline,
        rendered.values(),
        fields["content_digest"],
        recorded={} if recording is None else recording.labels(),
        replayed=fields["classification"]["replayed"],
        answered_from_key=fields["classification"]["answered_from_key"],
    )
    assert manifest.to_json() == stored, "the regenerated manifest differs from the cached one"
    return SharedDataset(entry, timeline, rendered, manifest, finished_at(timeline))
