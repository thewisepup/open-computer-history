from __future__ import annotations

import random
from collections.abc import Mapping
from pathlib import Path
from typing import NamedTuple, Protocol

from computer_history.sources import HistorySource, Source
from computer_history.synthetic.timeline import Timeline


class Feed(NamedTuple):
    source: Source
    history: HistorySource | None = None


class RenderedSource(Protocol):
    def observation_counts(self) -> Mapping[str, int]: ...

    def feed(self, folder: Path) -> Feed: ...


class Renderer(Protocol):
    @property
    def name(self) -> str: ...

    @property
    def streams(self) -> tuple[str, ...]: ...

    def render(self, timeline: Timeline, rng: random.Random) -> RenderedSource: ...
