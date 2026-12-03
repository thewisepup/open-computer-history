from __future__ import annotations

import random
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import NamedTuple, Protocol

from computer_history.sources import HistorySource, Source
from computer_history.synthetic.timeline import Timeline


def _all_shown(until: datetime | None) -> None:
    return None


class Feed(NamedTuple):
    """A source to ingest from, its history, and how to show it as it stood at an instant (None
    shows all of it)."""

    source: Source
    history: HistorySource | None = None
    show: Callable[[datetime | None], None] = _all_shown


class RenderedSource(Protocol):
    def observation_counts(self) -> Mapping[str, int]: ...

    def feed(self, folder: Path) -> Feed: ...


class Renderer(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def streams(self) -> tuple[str, ...]: ...

    def render(self, timeline: Timeline, rng: random.Random) -> RenderedSource: ...
