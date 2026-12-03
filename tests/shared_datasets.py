"""A synthetic dataset built once per test run in a cache every xdist worker shares, for tests that
only read it. A test that writes takes a `copy_dataset` copy of its entry."""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import pytest

from computer_history.synthetic import DatasetInputs, Manifest, Timeline, generate_timeline
from computer_history.synthetic.build import render_sources
from computer_history.synthetic.cache import CachedDataset, cached_dataset, dataset_key
from computer_history.synthetic.manifest import true_answers
from computer_history.synthetic.renderer import RenderedSource
from computer_history.synthetic.runs import finished_at

SharedDatasets = Callable[[DatasetInputs], "SharedDataset"]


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


def shared_datasets(root: Path) -> SharedDatasets:
    loaded: dict[DatasetInputs, SharedDataset] = {}

    def shared(inputs: DatasetInputs) -> SharedDataset:
        if inputs not in loaded:
            with _building(root, inputs):
                entry = cached_dataset(inputs, root)
            loaded[inputs] = _load(inputs, entry)
        return loaded[inputs]

    return shared


@contextmanager
def _building(root: Path, inputs: DatasetInputs) -> Iterator[None]:
    """Workers asking for one dataset at once wait for a single build instead of racing."""
    root.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(root / f".{dataset_key(inputs)}.lock", os.O_CREAT | os.O_RDWR)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


def _load(inputs: DatasetInputs, entry: CachedDataset) -> SharedDataset:
    timeline = generate_timeline(inputs)
    rendered = render_sources(timeline, inputs.seed)
    stored = entry.manifest_path.read_text(encoding="utf-8")
    fields = json.loads(stored)
    manifest = true_answers(
        inputs,
        timeline,
        rendered.values(),
        fields["content_digest"],
        answered_from_key=fields["classification"]["answered_from_key"],
    )
    assert manifest.to_json() == stored, "the regenerated manifest differs from the cached one"
    return SharedDataset(entry, timeline, rendered, manifest, finished_at(timeline))
