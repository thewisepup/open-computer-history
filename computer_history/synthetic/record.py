from __future__ import annotations

import dataclasses
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from computer_history.classify import (
    MIN_CONFIDENCE,
    ClassifyFailed,
    InvalidReply,
    ModelCallFailed,
    ModelClient,
    ModelReply,
    ModelRequest,
    ParsedLabel,
    parse_labels,
    project_name,
)
from computer_history.failures import CommandFailed
from computer_history.store import connect_immutable, to_utc
from computer_history.store.classification import window_record
from computer_history.synthetic.answer_key import AskedWindows, asked_windows, window_answer
from computer_history.synthetic.build import build_timeline
from computer_history.synthetic.generate import DatasetInputs, generate_timeline
from computer_history.synthetic.recordings import (
    RecordedLabel,
    Recording,
    write_recording,
)
from computer_history.synthetic.timeline import Timeline
from computer_history.text import match_key


class NothingRecorded(CommandFailed):
    pass


class RecordingModel(ModelClient):
    """Passes each call to the real model and keeps every valid label its replies give, by
    window start, with the cost of every call."""

    def __init__(self, client: ModelClient) -> None:
        self._client = client
        self.recorded: dict[datetime, RecordedLabel] = {}
        self.asked: set[datetime] = set()
        self.cost = 0.0
        self.replayed = 0
        self.answered_from_key = 0

    def labels(self) -> dict[datetime, RecordedLabel]:
        """None: a recording run replays no window."""
        return {}

    def complete(self, request: ModelRequest) -> ModelReply:
        asked = asked_windows(request)
        self.asked.update(to_utc(window) for window in asked.windows)
        try:
            reply = self._client.complete(request)
        except ModelCallFailed as exc:
            self.cost += 0.0 if exc.usage is None else exc.usage.cost
            raise
        self.cost += reply.usage.cost
        try:
            parsed = parse_labels(
                reply.text,
                cut_off=reply.cut_off,
                windows=asked.windows,
                projects=asked.projects,
                work_types=sorted(asked.work_types),
            )
        except InvalidReply:
            return reply
        for window, label in parsed.items():
            if isinstance(label, ParsedLabel):
                self.recorded[to_utc(window)] = recorded_label(label, asked)
        return reply


def recorded_label(label: ParsedLabel, asked: AskedWindows) -> RecordedLabel:
    """The label with its project written out by name."""
    project, description = label.project, None
    if label.proposal is not None:
        project, description = project_name(label.proposal.name), label.proposal.description
    elif project is not None:
        project = asked.handles.get(project, project)
    return RecordedLabel(
        project, label.work_type, label.confidence, label.summary, label.tags, description
    )


@dataclass(frozen=True)
class RecordedRun:
    """A recording made and saved, how many windows the model was asked about, how many of its
    labels name the answer key's project and work type, and why the run stopped early if it did."""

    recording: Recording
    path: Path
    asked: int
    projects_right: int
    work_types_right: int
    cost: float
    stopped: str | None = None

    @property
    def recorded(self) -> int:
        return len(self.recording.replies)


def record_replies(inputs: DatasetInputs, client: ModelClient, *, model: str) -> RecordedRun:
    """Build the dataset in a scratch folder with the model answering every call, save its
    labels as the dataset's recording and score them against the answer key."""
    timeline = generate_timeline(inputs)
    recorder = RecordingModel(client)
    stopped = None
    with tempfile.TemporaryDirectory(prefix="record-replies-") as scratch:
        try:
            built = build_timeline(
                timeline, Path(scratch), seed=inputs.seed, inputs=inputs, model=recorder
            )
        except ClassifyFailed as exc:
            stopped, labels = exc.message, dict(recorder.recorded)
        else:
            labels = _as_stored(built.db_path, recorder.recorded)
    if not labels:
        raise NothingRecorded(
            f"{model} gave no valid label for any of the {len(recorder.asked)} windows it was"
            f" asked about; nothing was recorded{'' if stopped is None else f' ({stopped})'}"
        )
    recording = Recording(inputs, model, labels)
    path = write_recording(recording)
    projects_right, work_types_right = _agreement(timeline, labels)
    return RecordedRun(
        recording,
        path,
        len(recorder.asked),
        projects_right,
        work_types_right,
        recorder.cost,
        stopped,
    )


def _as_stored(
    db_path: Path, recorded: Mapping[datetime, RecordedLabel]
) -> dict[datetime, RecordedLabel]:
    """Each recorded label, without the project the store refused to create for it."""
    conn = connect_immutable(db_path)
    try:
        kept: dict[datetime, RecordedLabel] = {}
        for start, label in recorded.items():
            record = window_record(conn, start)
            refused = (
                label.project is not None
                and label.confidence >= MIN_CONFIDENCE
                and record is not None
                and record.label is not None
                and record.project is None
            )
            kept[start] = (
                dataclasses.replace(label, project=None, description=None) if refused else label
            )
        return kept
    finally:
        conn.close()


def _agreement(timeline: Timeline, recorded: Mapping[datetime, RecordedLabel]) -> tuple[int, int]:
    """How many recorded labels name the answer key's project, and how many its work type."""
    projects = work_types = 0
    for start, label in recorded.items():
        answer = window_answer(timeline.stretches, start)
        named = None if label.project is None else match_key(label.project)
        projects += named == (None if answer.project is None else match_key(answer.project))
        work_types += label.work_type == answer.work_type
    return projects, work_types
