"""The projects a window may be labelled with."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from enum import Enum


class ProjectStatus(Enum):
    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    ARCHIVED = "archived"


@dataclass(frozen=True)
class ListedProject:
    id: int
    name: str
    description: str | None


def listed_projects(conn: sqlite3.Connection) -> list[ListedProject]:
    """The projects a window may be labelled with: neither archived nor merged, by match key."""
    rows = conn.execute(
        "SELECT id, name, description FROM projects"
        " WHERE status IN (?, ?) AND merged_into_id IS NULL ORDER BY match_key",
        (ProjectStatus.PROPOSED.value, ProjectStatus.CONFIRMED.value),
    )
    return [ListedProject(*row) for row in rows]
