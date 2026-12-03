"""The projects a window may be labelled with, and the ones the model proposes."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from typing import cast

from computer_history.store.timefmt import utc_iso
from computer_history.text import match_key


class ProjectStatus(Enum):
    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    ARCHIVED = "archived"


@dataclass(frozen=True)
class ListedProject:
    id: int
    name: str
    description: str | None
    status: ProjectStatus


def listed_projects(conn: sqlite3.Connection) -> list[ListedProject]:
    """The projects a window may be labelled with: neither archived nor merged, by match key."""
    rows = conn.execute(
        "SELECT id, name, description, status FROM projects"
        " WHERE status IN (?, ?) AND merged_into_id IS NULL ORDER BY match_key",
        (ProjectStatus.PROPOSED.value, ProjectStatus.CONFIRMED.value),
    )
    return [
        ListedProject(id, name, description, ProjectStatus(status))
        for id, name, description, status in rows
    ]


def project_for_name(conn: sqlite3.Connection, name: str) -> int | None:
    """The project a name labels: the one sharing its match key whatever its status, or the
    survivor its merges lead to; None when no project has that key."""
    row = conn.execute(
        "SELECT id, merged_into_id FROM projects WHERE match_key = ?", (match_key(name),)
    ).fetchone()
    seen: set[int] = set()
    while row is not None:
        project_id, merged_into = cast(tuple[int, int | None], tuple(row))
        if merged_into is None:
            return project_id
        if project_id in seen:
            raise RuntimeError(f"project {project_id} is merged into itself through a cycle")
        seen.add(project_id)
        row = conn.execute(
            "SELECT id, merged_into_id FROM projects WHERE id = ?", (merged_into,)
        ).fetchone()
    return None


def add_proposed_project(
    conn: sqlite3.Connection, name: str, description: str | None, *, created_at: datetime
) -> int:
    """Insert the model's project as proposed and return its id."""
    project_id = conn.execute(
        "INSERT INTO projects (name, match_key, description, status, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (name, match_key(name), description, ProjectStatus.PROPOSED.value, utc_iso(created_at)),
    ).lastrowid
    if project_id is None:
        raise RuntimeError("projects insert returned no id")
    return project_id
