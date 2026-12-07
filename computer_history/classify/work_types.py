from __future__ import annotations

import logging
import sqlite3
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import Enum

from computer_history.failures import CommandFailed
from computer_history.logs import fields
from computer_history.store import transaction
from computer_history.store.classification import (
    ActiveWorkType,
    NewWorkType,
    StoredBlock,
    active_work_types,
    blocks_between,
    insert_work_types,
    work_type_names,
)
from computer_history.text import duration, match_key

MAX_PROMPT_LINE_LENGTH = 300
MAX_NAME_WORDS = 3
NAME_PUNCTUATION = "-.&+'"
SUGGEST_LOOKBACK = timedelta(days=7)
SUGGEST_MIN_CLASSIFIED = timedelta(hours=4)
MIN_SUGGESTION_TIME = timedelta(hours=1)
UNTYPED_SHARE_FOR_NUDGE = 0.2

log = logging.getLogger(__name__)


class WorkTypeRefused(CommandFailed):
    """Work types refused before any was stored."""


class WorkTypeNudge(Enum):
    NONE_YET = "none-yet"
    SUGGEST = "suggest"
    UNTYPED = "untyped"


@dataclass(frozen=True)
class ClassifiedTime:
    """The last week's blocks, each with its time inside the week, and the active work types."""

    blocks: tuple[tuple[StoredBlock, timedelta], ...]
    active: tuple[ActiveWorkType, ...]

    @property
    def untyped_blocks(self) -> tuple[tuple[StoredBlock, timedelta], ...]:
        """The blocks with no active work type."""
        names = {w.name for w in self.active}
        return tuple((b, t) for b, t in self.blocks if b.work_type not in names)

    @property
    def total(self) -> timedelta:
        return sum((time for _, time in self.blocks), timedelta())

    @property
    def untyped(self) -> timedelta:
        return sum((time for _, time in self.untyped_blocks), timedelta())

    def too_little(self) -> str | None:
        """Why there is too little of the week to suggest work types from, or None."""
        days = f"the last {SUGGEST_LOOKBACK.days} days"
        if self.total < SUGGEST_MIN_CLASSIFIED:
            return (
                f"not enough activity yet: {_spent(self.total)} classified in {days},"
                f" suggestions need {_spent(SUGGEST_MIN_CLASSIFIED)}"
            )
        if self.active and self.untyped < MIN_SUGGESTION_TIME:
            return (
                f"not enough activity yet without a work type: {_spent(self.untyped)} of {days}"
                f" fits none, a suggestion needs {_spent(MIN_SUGGESTION_TIME)}"
            )
        return None


def classified_time(conn: sqlite3.Connection, now: datetime) -> ClassifiedTime:
    """The blocks of the week before the instant, each counted only for its part inside it."""
    start = now - SUGGEST_LOOKBACK
    return ClassifiedTime(
        tuple(
            (block, min(block.ended_at, now) - max(block.started_at, start))
            for block in blocks_between(conn, start, now)
        ),
        tuple(active_work_types(conn)),
    )


def _spent(span: timedelta) -> str:
    return duration(span.total_seconds())


def work_type_line(
    name: str, definition: str, includes: Sequence[str], excludes: Sequence[str]
) -> str:
    """The work type's line in the prompt's list."""
    line = f"- {name}: {definition}"
    if includes:
        line += f" (includes: {', '.join(includes)})"
    if excludes:
        line += f" (not: {', '.join(excludes)})"
    return line


def add_new_work_types(
    conn: sqlite3.Connection, requested: Sequence[NewWorkType], *, now: datetime
) -> list[NewWorkType]:
    """Store all the work types in one transaction, or none of them if any is refused."""
    if not requested:
        raise WorkTypeRefused("no work type given")
    cleaned = [_cleaned(work_type) for work_type in requested]
    with transaction(conn):
        taken = work_type_names(conn)
        known = {match_key(w.name): w.name for w in active_work_types(conn)}
        for work_type in cleaned:
            key = match_key(work_type.name)
            if key in taken:
                raise WorkTypeRefused(f'"{work_type.name}" is already the work type "{taken[key]}"')
            if key in known:
                raise WorkTypeRefused(f'"{work_type.name}" is given twice')
            known[key] = work_type.name
        resolved = [_resolved(work_type, known) for work_type in cleaned]
        try:
            insert_work_types(conn, resolved, created_at=now)
        except sqlite3.IntegrityError:
            raise WorkTypeRefused(
                "a work type with one of these names was added meanwhile; nothing stored"
            ) from None
    log.info("work types added", extra=fields(inserted=len(resolved)))
    return resolved


def addable_work_type(work_type: NewWorkType, active: Mapping[str, str]) -> NewWorkType:
    """The work type as add would store it beside the active types (names by match key), or
    WorkTypeRefused when add would refuse it."""
    cleaned = _cleaned(work_type)
    return _resolved(cleaned, {**active, match_key(cleaned.name): cleaned.name})


def work_type_nudge(conn: sqlite3.Connection, *, now: datetime) -> WorkTypeNudge | None:
    """Whether the last week is enough to suggest work types while none exist, or, once some
    do, whether suggestions would help with too much of it fitting none."""
    week = classified_time(conn, now)
    if not week.active:
        return WorkTypeNudge.NONE_YET if week.too_little() else WorkTypeNudge.SUGGEST
    if week.too_little() is None and week.untyped > week.total * UNTYPED_SHARE_FOR_NUDGE:
        return WorkTypeNudge.UNTYPED
    return None


def _cleaned(work_type: NewWorkType) -> NewWorkType:
    name = " ".join(unicodedata.normalize("NFKC", work_type.name).lower().split())
    words = len(name.split())
    if not 1 <= words <= MAX_NAME_WORDS:
        raise WorkTypeRefused(
            f'"{name}" has {words} words; a work-type name has 1 to {MAX_NAME_WORDS}'
        )
    if not all(c.isalnum() or c == " " or c in NAME_PUNCTUATION for c in name) or not match_key(
        name
    ):
        raise WorkTypeRefused(
            f'"{name}" may hold only letters, digits, spaces and {NAME_PUNCTUATION}'
        )
    definition = _one_line(work_type.definition, f'the definition of "{name}"')
    if not definition:
        raise WorkTypeRefused(f'"{name}" needs a definition')
    includes: list[str] = []
    for synonym in work_type.includes:
        cleaned = _one_line(synonym, f'an includes of "{name}"')
        if cleaned and cleaned not in includes:
            includes.append(cleaned)
    return NewWorkType(name, definition, tuple(includes), work_type.excludes)


def _one_line(text: str, what: str) -> str:
    if not all(c.isprintable() for c in text):
        raise WorkTypeRefused(f"{what} must be one line of printable text")
    return " ".join(text.split())


def _resolved(work_type: NewWorkType, known: dict[str, str]) -> NewWorkType:
    excludes: list[str] = []
    for reference in work_type.excludes:
        key = match_key(reference)
        if key not in known:
            raise WorkTypeRefused(
                f'"{work_type.name}" says not "{reference.strip()}", which is not a work type'
            )
        if key == match_key(work_type.name):
            raise WorkTypeRefused(f'"{work_type.name}" says not itself')
        if known[key] not in excludes:
            excludes.append(known[key])
    resolved = replace(work_type, excludes=tuple(excludes))
    line = work_type_line(resolved.name, resolved.definition, resolved.includes, excludes)
    if len(line) > MAX_PROMPT_LINE_LENGTH:
        raise WorkTypeRefused(
            f'the prompt line for "{resolved.name}" is {len(line)} characters, over the'
            f" {MAX_PROMPT_LINE_LENGTH} allowed: shorten its definition, includes or not"
        )
    return resolved
