"""The work types the model may choose from, and adding them."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import cast

from computer_history.store.db import transaction
from computer_history.store.timefmt import utc_iso
from computer_history.text import match_key


class WorkTypeStatus(Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True)
class ActiveWorkType:
    """An active work type, with the names of the active types it must not be mistaken for."""

    id: int
    name: str
    definition: str
    includes: tuple[str, ...] = ()
    excludes: tuple[str, ...] = ()


@dataclass(frozen=True)
class NewWorkType:
    """A work type to add, with the names of the types it must not be mistaken for."""

    name: str
    definition: str
    includes: tuple[str, ...] = ()
    excludes: tuple[str, ...] = ()


def active_work_types(conn: sqlite3.Connection) -> list[ActiveWorkType]:
    """The active work types that were not merged away, by match key."""
    rows = conn.execute(
        'SELECT id, name, definition, includes, "not" FROM work_types'
        " WHERE status = ? AND merged_into_id IS NULL ORDER BY match_key",
        (WorkTypeStatus.ACTIVE.value,),
    ).fetchall()
    names: dict[int, str] = {row[0]: row[1] for row in rows}
    return [
        ActiveWorkType(
            id,
            name,
            definition,
            tuple(cast(list[str], json.loads(includes or "[]"))),
            tuple(names[i] for i in cast(list[int], json.loads(excludes or "[]")) if i in names),
        )
        for id, name, definition, includes, excludes in rows
    ]


def work_type_names(conn: sqlite3.Connection) -> dict[str, str]:
    """Every work type's name by its match key, whatever its status."""
    return dict(conn.execute("SELECT match_key, name FROM work_types"))


def add_work_types(
    conn: sqlite3.Connection,
    resolve: Callable[[dict[str, str], list[ActiveWorkType]], Sequence[NewWorkType]],
    *,
    created_at: datetime,
) -> list[NewWorkType]:
    """Add the work types resolve picks, given the stored names and active types, in one
    transaction or not at all."""
    with transaction(conn):
        new = list(resolve(work_type_names(conn), active_work_types(conn)))
        _insert(conn, new, created_at)
    return new


def _insert(conn: sqlite3.Connection, new: Sequence[NewWorkType], created_at: datetime) -> None:
    ids = [
        cast(
            int,
            conn.execute(
                "INSERT INTO work_types (name, match_key, definition, includes, status,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    work_type.name,
                    match_key(work_type.name),
                    work_type.definition,
                    json.dumps(list(work_type.includes)) if work_type.includes else None,
                    WorkTypeStatus.ACTIVE.value,
                    utc_iso(created_at),
                ),
            ).lastrowid,
        )
        for work_type in new
    ]
    active = {match_key(w.name): w.id for w in active_work_types(conn)}
    for work_type_id, work_type in zip(ids, new, strict=True):
        if work_type.excludes:
            excluded = [active[match_key(name)] for name in work_type.excludes]
            conn.execute(
                'UPDATE work_types SET "not" = ? WHERE id = ?',
                (json.dumps(excluded), work_type_id),
            )
