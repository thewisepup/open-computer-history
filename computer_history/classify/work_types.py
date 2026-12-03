from __future__ import annotations

import logging
import sqlite3
import unicodedata
from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime, timedelta
from enum import Enum

from computer_history.failures import CommandFailed
from computer_history.logs import fields
from computer_history.store import (
    NewWorkType,
    active_work_types,
    add_work_types,
    labelled_time_since,
    work_type_names,
)
from computer_history.text import match_key

MAX_PROMPT_LINE_LENGTH = 300
MAX_NAME_WORDS = 3
NAME_PUNCTUATION = "-.&+'"
SUGGEST_LOOKBACK = timedelta(days=7)
SUGGEST_MIN_CLASSIFIED = timedelta(hours=4)

log = logging.getLogger(__name__)


class WorkTypeRefused(CommandFailed):
    """Work types refused before any was stored."""


class WorkTypeNudge(Enum):
    NONE_YET = "none-yet"
    SUGGEST = "suggest"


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
    """Store the work types, each cleaned and its "not" references named as stored, refusing
    them all if any is invalid, taken or names an unknown type."""
    if not requested:
        raise WorkTypeRefused("no work type given")
    cleaned = [_cleaned(work_type) for work_type in requested]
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
    add_work_types(conn, resolved, created_at=now)
    log.info("work types added", extra=fields(inserted=len(resolved)))
    return resolved


def work_type_nudge(conn: sqlite3.Connection, *, now: datetime) -> WorkTypeNudge | None:
    """With no active work type, whether enough of the last week is classified to suggest some."""
    if active_work_types(conn):
        return None
    if labelled_time_since(conn, now - SUGGEST_LOOKBACK) < SUGGEST_MIN_CLASSIFIED:
        return WorkTypeNudge.NONE_YET
    return WorkTypeNudge.SUGGEST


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
