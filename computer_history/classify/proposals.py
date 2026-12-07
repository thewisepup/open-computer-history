from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from computer_history.classify.labels import (
    MIN_CONFIDENCE,
    NEW_PROJECT,
    NO_PROJECT,
    ParsedLabel,
)
from computer_history.classify.work_types import NAME_PUNCTUATION
from computer_history.store.classification import add_proposed_project, project_for_name
from computer_history.text import match_key

MAX_PROPOSALS_PER_RUN = 3
MAX_NAME_LENGTH = 48

_SPACES = re.compile(" +")


class ProposalRefused(Enum):
    NAME = "name"
    RUN_CAP = "run-cap"


@dataclass(frozen=True)
class Attribution:
    """The project a window gets, and whether its proposal made a new row or was refused."""

    project_id: int | None
    proposed: bool = False
    refused: ProposalRefused | None = None


def attribute(
    conn: sqlite3.Connection,
    label: ParsedLabel,
    listed: Mapping[str, int],
    *,
    may_propose: bool,
    now: datetime,
) -> Attribution:
    """The project the window's label gets, proposing a new one when its name matches none."""
    if label.confidence < MIN_CONFIDENCE:
        return Attribution(None)
    if label.proposal is None:
        return Attribution(None if label.project is None else listed[label.project])
    name = project_name(label.proposal.name)
    if name is None:
        return Attribution(None, refused=ProposalRefused.NAME)
    found = project_for_name(conn, name)
    if found is not None:
        return Attribution(found)
    if not may_propose:
        return Attribution(None, refused=ProposalRefused.RUN_CAP)
    added = add_proposed_project(conn, name, label.proposal.description, created_at=now)
    return Attribution(added.id, proposed=added.created)


def project_name(raw: str) -> str | None:
    """The proposed name cleaned for storing, or None when it breaks the name rules."""
    normalised = unicodedata.normalize("NFKC", raw)
    stripped = "".join(c for c in normalised if unicodedata.category(c) != "Cf")
    name = _SPACES.sub(" ", stripped).strip(" ")
    if not 1 <= len(name) <= MAX_NAME_LENGTH:
        return None
    if not all(c.isalnum() or c == " " or c in NAME_PUNCTUATION for c in name):
        return None
    if not any(c.isalnum() for c in name) or match_key(name) in (NEW_PROJECT, NO_PROJECT):
        return None
    return name
