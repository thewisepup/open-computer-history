from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import cast

from computer_history.classify import NO_PROJECT, ParsedLabel, parse_labels
from computer_history.failures import CommandFailed
from computer_history.store import replace_atomically, to_utc, utc_iso
from computer_history.synthetic.generate import DatasetInputs

RECORDINGS_FOLDER = Path(__file__).resolve().parent / "recordings"
RECORDING_FORMAT = 1
CHECKED_WINDOW = "checked"


class ScriptedFailure(Enum):
    """A call a replayed window makes fail, as a hand-written recording asks."""

    MALFORMED = "malformed"
    TIMEOUT = "timeout"
    RATE_LIMITED = "rate-limited"


@dataclass(frozen=True)
class RecordedLabel:
    """One window's label as the model gave it, its project by name (None for none) with the
    description of a project it proposed."""

    project: str | None
    work_type: str | None
    confidence: float
    summary: str
    tags: tuple[str, ...]
    description: str | None = None


RecordedReply = RecordedLabel | ScriptedFailure


@dataclass(frozen=True)
class Recording:
    """The replies one model gave for one dataset, by window start."""

    inputs: DatasetInputs
    model: str
    replies: Mapping[datetime, RecordedReply] = field(default_factory=dict[datetime, RecordedReply])

    @property
    def dataset(self) -> str:
        return dataset_name(self.inputs)

    def labels(self) -> dict[datetime, RecordedLabel]:
        return {
            start: reply
            for start, reply in self.replies.items()
            if isinstance(reply, RecordedLabel)
        }


class RecordingUnreadable(CommandFailed):
    pass


def dataset_name(inputs: DatasetInputs) -> str:
    """The dataset's name in its recording's file name: persona, scenario, tier and seed, then
    each other input that is not its default."""
    parts = [inputs.persona, inputs.scenario, inputs.tier, f"seed{inputs.seed}"]
    if inputs.start != DatasetInputs.start:
        parts.append(f"start{inputs.start.isoformat()}")
    if inputs.timezone != DatasetInputs.timezone:
        parts.append(inputs.timezone.replace("/", "_"))
    if inputs.heavy != DatasetInputs.heavy:
        parts.append(f"heavy{inputs.heavy:g}")
    return "-".join(parts)


def recording_path(inputs: DatasetInputs) -> Path:
    """Where the dataset's recording is committed, beside this package."""
    return RECORDINGS_FOLDER / f"{dataset_name(inputs)}.json"


def dataset_recording(inputs: DatasetInputs) -> Recording | None:
    """The dataset's committed recording, or None when it has none."""
    path = recording_path(inputs)
    recording = read_recording(path)
    if recording is None:
        return None
    if recording.inputs != inputs:
        raise RecordingUnreadable(f"the recording {path} is for other dataset inputs")
    if any(isinstance(reply, ScriptedFailure) for reply in recording.replies.values()):
        raise RecordingUnreadable(
            f"the recording {path} scripts failed calls, which only a hand-made replay may"
        )
    return recording


def read_recording(path: Path) -> Recording | None:
    """The recording in the file, or None when there is none."""
    try:
        found: object = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise RecordingUnreadable(f"cannot read the recording {path}: {exc}") from exc
    try:
        document = cast(Mapping[str, object], found)
        if document["format"] != RECORDING_FORMAT:
            raise ValueError(f"format {document['format']!r}, not {RECORDING_FORMAT}")
        replies = cast(Mapping[str, Mapping[str, object]], document["replies"])
        given = cast(Mapping[str, str | int | float], document["inputs"])
        parsed = {to_utc(start): _reply(start, body) for start, body in replies.items()}
        inputs = DatasetInputs(
            str(given["persona"]),
            str(given["scenario"]),
            str(given["tier"]),
            int(given["seed"]),
            date.fromisoformat(str(given["start"])),
            str(given["timezone"]),
            float(given["heavy"]),
        )
        return Recording(
            inputs,
            str(document["model"]),
            parsed,
        )
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise RecordingUnreadable(f"the recording {path} is malformed: {exc!r}") from exc


def write_recording(recording: Recording) -> Path:
    """Save the recording where its dataset's build reads it, and return the path."""
    replies = {
        utc_iso(start): {"failure": reply.value}
        if isinstance(reply, ScriptedFailure)
        else {**asdict(reply), "tags": list(reply.tags)}
        for start, reply in sorted(recording.replies.items())
    }
    document = {
        "format": RECORDING_FORMAT,
        "dataset": recording.dataset,
        "inputs": {**asdict(recording.inputs), "start": recording.inputs.start.isoformat()},
        "model": recording.model,
        "replies": replies,
    }
    text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    path = recording_path(recording.inputs)
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_atomically(path, lambda staged: staged.write_text(text, encoding="utf-8"))
    return path


def _reply(start: str, body: Mapping[str, object]) -> RecordedReply:
    """The window's recorded reply, its summary and tags cleaned as the classifier cleans them."""
    if "failure" in body:
        return ScriptedFailure(body["failure"])
    project, work_type, description = (
        _text(body.get(name)) for name in ("project", "work_type", "description")
    )
    label = {
        "window": CHECKED_WINDOW,
        "project": NO_PROJECT,
        "new_project": None,
        "confidence": body["confidence"],
        "summary": body["summary"],
        "tags": body["tags"],
    }
    checked = parse_labels(
        json.dumps({"labels": [label]}),
        cut_off=False,
        windows=[CHECKED_WINDOW],
        projects=[],
        work_types=[],
    )[CHECKED_WINDOW]
    if not isinstance(checked, ParsedLabel):
        raise ValueError(f"the label for {start} is invalid ({checked.value})")
    return RecordedLabel(
        project, work_type, checked.confidence, checked.summary, checked.tags, description
    )


def _text(value: object) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{value!r} is not text")
    return value
