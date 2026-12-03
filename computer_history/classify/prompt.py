from __future__ import annotations

from collections.abc import Sequence

from computer_history.classify.client import Message, ModelRequest, Role
from computer_history.classify.digest import digest, window_key
from computer_history.classify.labels import MAX_TAGS, NO_PROJECT, NO_WORK_TYPE, reply_schema
from computer_history.classify.windows import WindowActivity
from computer_history.classify.work_types import work_type_line
from computer_history.store import ActiveWorkType, ListedProject

SCHEMA_NAME = "window_labels"
MAX_BATCH_WINDOWS = 6
OUTPUT_TOKENS_PER_WINDOW = 300
RULES = (
    "You label how a person spent five-minute classification windows of computer activity.",
    "Give every window exactly one label, naming the window as it is named in its digest.",
    "project: the outcome the time went toward, from the project list, or"
    f' "{NO_PROJECT}" when it was not project work. A project is an outcome, never a kind of'
    " activity.",
    "confidence: how sure you are of the project, from 0 to 1.",
    "summary: one line saying what was done.",
    f"tags: up to {MAX_TAGS} short lowercase words worth searching for later.",
    "[secret:...] marks a secret removed from the activity.",
)


def build_request(
    batch: Sequence[WindowActivity],
    projects: Sequence[ListedProject],
    work_types: Sequence[ActiveWorkType],
) -> ModelRequest:
    """One call labelling the batch: the rules and lists, then each window's digest."""
    system = [*RULES, "", "Projects:"]
    system += [_listed(p.name, p.description) for p in projects] or ["(none yet)"]
    if work_types:
        system += [
            "",
            f'work_type: the kind of labor, from this list, or "{NO_WORK_TYPE}" when none fits;'
            ' "includes" names other words for a type, "not" the types it must not be taken for.',
            "Work types:",
            *(work_type_line(w.name, w.definition, w.includes, w.excludes) for w in work_types),
        ]
    return ModelRequest(
        messages=(
            Message(Role.SYSTEM, "\n".join(system)),
            Message(Role.USER, "\n\n".join(digest(activity) for activity in batch)),
        ),
        schema_name=SCHEMA_NAME,
        schema=reply_schema(
            [window_key(activity.start) for activity in batch],
            [p.name for p in projects],
            [w.name for w in work_types],
        ),
        max_tokens=OUTPUT_TOKENS_PER_WINDOW * len(batch),
    )


def _listed(name: str, description: str | None) -> str:
    return f"- {name}: {description}" if description else f"- {name}"
