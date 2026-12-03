from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from computer_history.classify.labels import NEW_PROJECT, NO_PROJECT, ParsedLabel
from computer_history.classify.work_types import NAME_PUNCTUATION
from computer_history.store import add_proposed_project, project_for_name
from computer_history.text import match_key

MIN_CONFIDENCE = 0.5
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
    """The window's project: none below the confidence floor, a listed one by name, or the one
    a proposed name resolves to, made as a proposed project when no project has its match key
    and the run may still propose."""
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
    return Attribution(
        add_proposed_project(conn, name, label.proposal.description, created_at=now),
        proposed=True,
    )


def project_name(raw: str) -> str | None:
    """The proposed name as stored: NFKC-normalised, format characters stripped, runs of spaces
    collapsed; None unless it is 1 to 48 letters, digits, spaces and -.&+' with at least one
    letter or digit, and not a word the reply's project field reserves."""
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
