from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, TypedDict, Unpack

if TYPE_CHECKING:
    from computer_history.classify import NeedsYouKind
    from computer_history.logs.units import Outcome


class Fields(TypedDict, total=False):
    outcome: Outcome
    duration_ms: int
    inserted: int
    skipped: int
    held_back: int
    rejected: int
    failed: int
    windows: int
    labelled: int
    afk: int
    empty: int
    unobserved: int
    capped: int
    blocks: int
    calls: int
    call: int
    taken_again: int
    relabelled: int
    through_run: int | None
    bootstrap_finished: bool
    proposed: int
    proposals_refused: int
    suggestions: int
    dropped: int
    refused: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    confidence: float
    project_id: int | None
    work_type_id: int | None
    classification_run: int | None
    window_start: str
    model: str
    chunk: int
    chunks: int
    chunks_done: int
    scanned: int
    observations: int
    projected: int
    unlogged: int
    signals_before: int
    signals_after: int
    failed_cycles: int
    streak: int
    retry_s: int
    interval_s: float
    line: int | str
    observation_id: int
    event_id: int | str | None
    stream: str | None
    streams: object
    source: str
    bucket: str
    bucket_created: str
    raw_id: str
    file: str
    path: str
    target: str
    spool: str
    db: str
    aw_url: str
    commit: str
    keychain_service: str
    unmet: list[str]
    waits_for_spool: bool
    waits_for_activitywatch: bool
    needs_you: NeedsYouKind
    failures: list[dict[str, object]]
    error: str
    title: str | None
    start: str
    end: str
    ends: str
    failing_since: str
    allow_shrink: bool
    shrink: bool
    forced: bool
    shown: bool


def fields(**kw: Unpack[Fields]) -> dict[str, object]:
    """A record's extra= dict from typed keywords, an Enum written as its value."""
    return {key: value.value if isinstance(value, Enum) else value for key, value in kw.items()}
