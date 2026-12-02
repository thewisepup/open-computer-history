"""The work types the model may choose from."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from enum import Enum


class WorkTypeStatus(Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"


@dataclass(frozen=True)
class ActiveWorkType:
    id: int
    name: str
    definition: str


def active_work_types(conn: sqlite3.Connection) -> list[ActiveWorkType]:
    """The active work types that were not merged away, by match key."""
    rows = conn.execute(
        "SELECT id, name, definition FROM work_types"
        " WHERE status = ? AND merged_into_id IS NULL ORDER BY match_key",
        (WorkTypeStatus.ACTIVE.value,),
    )
    return [ActiveWorkType(*row) for row in rows]
