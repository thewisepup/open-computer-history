"""Recorded model replies: dev record-replies saves a model's labels by window start, builds
replay them before the answer key whatever the prompt says, and every committed recording
covers its dataset."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from fake_host import FakeHost
from store_answers import expected_blocks, expected_outcomes, stored_blocks, stored_outcomes

from computer_history import cli
from computer_history.classify import (
    API_KEY_ACCOUNT,
    MODEL,
    Message,
    ModelClient,
    ModelRateLimited,
    ModelReply,
    ModelRequest,
    ModelTimeout,
    Role,
    parse_labels,
    window_key,
)
from computer_history.classify.labels import (
    NEW_PROJECT,
    NO_PROJECT,
    NO_WORK_TYPE,
    InvalidReply,
    Rejection,
    reply_schema,
)
from computer_history.cli import dev as cli_dev
from computer_history.cli.dev import recorded_lines
from computer_history.model_eval import EVAL_API_KEY_SERVICE, NO_EVAL_API_KEY
from computer_history.store import connect_immutable, to_utc, utc_iso
from computer_history.store.classification import CLASSIFICATION_WINDOW, window_record
from computer_history.synthetic import (
    CachedDataset,
    Dataset,
    DatasetInputs,
    NothingRecorded,
    RecordingUnreadable,
    build_dataset,
    cache_root,
    cached_dataset,
    generate_timeline,
    record_replies,
)
from computer_history.synthetic import recordings as recordings_module
from computer_history.synthetic.answer_key import AnswerKeyModel
from computer_history.synthetic.devdb import replayed_and_answered
from computer_history.synthetic.manifest import Manifest
from computer_history.synthetic.recordings import (
    RECORDING_FORMAT,
    RECORDINGS_FOLDER,
    RecordedLabel,
    Recording,
    ScriptedFailure,
    read_recording,
    recording_path,
    write_recording,
)
from computer_history.synthetic.replay import ReplayModel
from computer_history.text import match_key

TYPICAL_DAY = DatasetInputs("developer", "typical", "day", 1)
TYPICAL_DAY_ARGS = ("--persona", "developer", "--scenario", "typical", "--tier", "day")
MAX_UNRECORDED_SHARE = 0.2
EVAL_KEY = "sk-or-eval-test"
REPLAYED_SUMMARY = "Replayed from a recording"
NOT_JSON = "not json"
INVENTED = {"name": "Zeta Side Project", "description": "Something new"}


@pytest.fixture
def recordings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    folder = tmp_path / "recordings"
    monkeypatch.setattr(recordings_module, "RECORDINGS_FOLDER", folder)
    return folder


@pytest.fixture(scope="module")
def plain(tmp_path_factory: pytest.TempPathFactory) -> Dataset:
    return build_dataset(TYPICAL_DAY, tmp_path_factory.mktemp("plain"))


@pytest.fixture
def opened() -> Iterator[list[sqlite3.Connection]]:
    conns: list[sqlite3.Connection] = []
    yield conns
    for conn in conns:
        conn.close()


def _labelled(manifest: Manifest) -> list[datetime]:
    """The windows the manifest expects a label on, oldest first."""
    found: list[datetime] = []
    for block in manifest.classification.blocks:
        at = block.start
        while at < block.end:
            found.append(at)
            at += CLASSIFICATION_WINDOW
    return found


def _matches_its_manifest(dataset: Dataset) -> sqlite3.Connection:
    conn = connect_immutable(dataset.db_path)
    assert stored_outcomes(conn, dataset.manifest) == expected_outcomes(dataset.manifest)
    assert stored_blocks(conn, dataset.manifest) == expected_blocks(dataset.manifest)
    return conn


def test_a_build_replays_each_recorded_window_and_asks_the_answer_key_for_the_rest(
    plain: Dataset, recordings: Path, tmp_path: Path, opened: list[sqlite3.Connection]
) -> None:
    chosen = _labelled(plain.manifest)[::3]
    replies = {
        start: RecordedLabel("Computer History", "review", 0.8, REPLAYED_SUMMARY, ("replayed",))
        for start in chosen
    }
    write_recording(Recording(TYPICAL_DAY, "fake/model", replies))

    replayed = build_dataset(TYPICAL_DAY, tmp_path / "replayed")

    asked = plain.classify_runs.replayed + plain.classify_runs.answered_from_key
    assert replayed.classify_runs.replayed == replayed.manifest.classification.replayed
    assert replayed.classify_runs.replayed == len(chosen)
    assert replayed.classify_runs.answered_from_key == asked - len(chosen)
    conn = _matches_its_manifest(replayed)
    opened.append(conn)
    for start in chosen:
        record = window_record(conn, start)
        assert record is not None and record.label is not None and record.project is not None
        assert (match_key(record.project), record.work_type) == ("computer history", "review")
        assert record.label.summary == REPLAYED_SUMMARY
    assert any(b.summary == REPLAYED_SUMMARY for b in replayed.manifest.classification.blocks)


def _request(prompt: str, windows: list[str]) -> ModelRequest:
    messages = (Message(Role.SYSTEM, prompt), Message(Role.USER, "Projects:\n- #7 (Pixel Notes)"))
    schema = reply_schema(windows, ["ledger-api", "#7"], ["coding", "review"])
    return ModelRequest(messages, "labels", schema, 4000)


def test_a_replayed_label_ignores_the_prompt_and_names_projects_in_the_request_s_words(
    plain: Dataset,
) -> None:
    starts = _labelled(plain.manifest)[:4]
    windows = [window_key(start) for start in starts]
    recording = Recording(
        TYPICAL_DAY,
        "fake/model",
        {
            starts[0]: RecordedLabel("Ledger API", "coding", 0.9, "Wrote the API", ("api",)),
            starts[1]: RecordedLabel("pixel notes", None, 0.7, "Sketched notes", ()),
            starts[2]: RecordedLabel("Brand New", "astrology", 0.6, "Started it", (), "A plan"),
        },
    )

    replies = [
        ReplayModel(plain.timeline, recording).complete(_request(prompt, windows))
        for prompt in ("one prompt", "a reworded prompt with another digest")
    ]

    assert replies[0].text == replies[1].text
    labels = json.loads(replies[0].text)["labels"]
    assert [(lb["project"], lb["new_project"], lb["work_type"]) for lb in labels[:3]] == [
        ("ledger-api", None, "coding"),
        ("#7", None, NO_WORK_TYPE),
        (NEW_PROJECT, {"name": "Brand New", "description": "A plan"}, "astrology"),
    ]
    assert labels[3]["summary"] != REPLAYED_SUMMARY
    parsed = parse_labels(
        replies[0].text,
        cut_off=False,
        windows=windows,
        projects=["ledger-api", "#7"],
        work_types=["coding", "review"],
    )
    unknown = parsed[windows[2]]
    assert not isinstance(unknown, Rejection) and unknown.work_type is None


@pytest.mark.parametrize(
    ("failure", "raised"),
    [(ScriptedFailure.TIMEOUT, ModelTimeout), (ScriptedFailure.RATE_LIMITED, ModelRateLimited)],
)
def test_a_scripted_failure_fails_every_call_that_asks_for_its_window(
    plain: Dataset, failure: ScriptedFailure, raised: type[Exception]
) -> None:
    starts = _labelled(plain.manifest)[:2]
    recording = Recording(TYPICAL_DAY, "fake/model", {starts[1]: failure})

    with pytest.raises(raised):
        ReplayModel(plain.timeline, recording).complete(
            _request("prompt", [window_key(start) for start in starts])
        )


def test_a_scripted_malformed_reply_is_rejected_as_not_json(plain: Dataset) -> None:
    starts = _labelled(plain.manifest)[:1]
    windows = [window_key(start) for start in starts]
    recording = Recording(TYPICAL_DAY, "fake/model", {starts[0]: ScriptedFailure.MALFORMED})

    reply = ReplayModel(plain.timeline, recording).complete(_request("prompt", windows))

    with pytest.raises(InvalidReply) as rejected:
        parse_labels(reply.text, cut_off=False, windows=windows, projects=[], work_types=[])
    assert rejected.value.rejection is Rejection.NOT_JSON


def test_a_recording_reads_back_as_written_with_its_scripted_failures(
    plain: Dataset, recordings: Path
) -> None:
    starts = _labelled(plain.manifest)[:3]
    recording = Recording(
        TYPICAL_DAY,
        "fake/model",
        {
            starts[0]: RecordedLabel("Ledger API", "coding", 0.9, "Wrote the API", ("api",)),
            starts[1]: RecordedLabel(None, None, 0.2, "Read the news", ()),
            starts[2]: ScriptedFailure.TIMEOUT,
        },
    )

    path = write_recording(recording)

    assert path == recordings / "developer-typical-day-seed1.json" == recording_path(TYPICAL_DAY)
    assert read_recording(path) == recording


@pytest.mark.parametrize(
    ("written", "says"),
    [
        ('{"format": 1, "replies": ', "cannot read the recording"),
        ('{"format": 99}', "is malformed"),
    ],
)
def test_an_unreadable_recording_fails_the_build_and_names_the_file(
    recordings: Path, tmp_path: Path, written: str, says: str
) -> None:
    path = recording_path(TYPICAL_DAY)
    path.parent.mkdir(parents=True)
    path.write_text(written, encoding="utf-8")

    with pytest.raises(RecordingUnreadable, match=f"{says}.*") as failed:
        build_dataset(TYPICAL_DAY, tmp_path / "unread")
    assert str(path) in str(failed.value)


def test_a_recording_with_scripted_failures_fails_the_dataset_build(
    plain: Dataset, recordings: Path, tmp_path: Path
) -> None:
    [first, *_] = _labelled(plain.manifest)
    write_recording(Recording(TYPICAL_DAY, "fake/model", {first: ScriptedFailure.TIMEOUT}))

    with pytest.raises(RecordingUnreadable, match="scripts failed calls"):
        build_dataset(TYPICAL_DAY, tmp_path / "scripted")


def test_a_hand_written_label_is_cleaned_as_the_classifier_cleans_it_or_refused(
    plain: Dataset, recordings: Path
) -> None:
    [first, second, *_] = _labelled(plain.manifest)
    label = {"project": None, "work_type": None, "confidence": 0.9}
    replies = {
        utc_iso(first): {**label, "summary": "  Spaced   summary ", "tags": ["Rust", "rust"]},
        utc_iso(second): {**label, "summary": "", "tags": []},
    }
    document = {
        "format": RECORDING_FORMAT,
        "dataset": "developer-typical-day-seed1",
        "inputs": {**dataclasses.asdict(TYPICAL_DAY), "start": TYPICAL_DAY.start.isoformat()},
        "model": "fake/model",
        "replies": replies,
    }
    path = recording_path(TYPICAL_DAY)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(RecordingUnreadable, match="is invalid .empty-summary."):
        read_recording(path)
    del replies[utc_iso(second)]
    path.write_text(json.dumps(document), encoding="utf-8")
    recording = read_recording(path)
    assert recording is not None
    assert recording.replies[first] == RecordedLabel(None, None, 0.9, "Spaced summary", ("rust",))


def test_a_recording_for_other_inputs_fails_the_build(recordings: Path, tmp_path: Path) -> None:
    write_recording(Recording(dataclasses.replace(TYPICAL_DAY, seed=2), "fake/model"))
    recording_path(dataclasses.replace(TYPICAL_DAY, seed=2)).rename(recording_path(TYPICAL_DAY))

    with pytest.raises(RecordingUnreadable, match="is for other dataset inputs"):
        build_dataset(TYPICAL_DAY, tmp_path / "other")


class SometimesWrong(ModelClient):
    """Answers like the answer key, except its first reply is not JSON, each later reply's first
    label names no work type, and one label proposes a project the timeline never had."""

    def __init__(self, inputs: DatasetInputs) -> None:
        self.key = AnswerKeyModel(generate_timeline(inputs))
        self.calls = 0
        self.cost = 0.0
        self.untyped: set[datetime] = set()
        self.invented: datetime | None = None

    def complete(self, request: ModelRequest) -> ModelReply:
        self.calls += 1
        reply = self.key.complete(request)
        self.cost += reply.usage.cost
        if self.calls == 1:
            return dataclasses.replace(reply, text=NOT_JSON)
        document = json.loads(reply.text)
        first = document["labels"][0]
        if first.get("work_type", NO_WORK_TYPE) != NO_WORK_TYPE:
            first["work_type"] = NO_WORK_TYPE
            self.untyped.add(to_utc(first["window"]))
        named = [label for label in document["labels"] if label["project"] != NO_PROJECT]
        if self.invented is None and named:
            named[0].update(project=NEW_PROJECT, new_project=INVENTED, confidence=0.9)
            self.invented = to_utc(named[0]["window"])
        return dataclasses.replace(reply, text=json.dumps(document))


def test_record_replies_saves_each_valid_label_and_scores_it_and_a_build_replays_them(
    recordings: Path, tmp_path: Path, opened: list[sqlite3.Connection]
) -> None:
    model = SometimesWrong(TYPICAL_DAY)

    run = record_replies(TYPICAL_DAY, model, model="fake/model")

    assert run.path == recording_path(TYPICAL_DAY) and read_recording(run.path) == run.recording
    assert run.recording.model == "fake/model" and run.cost == pytest.approx(model.cost)
    assert run.stopped is None and 0 < run.recorded <= run.asked
    untyped = model.untyped & set(run.recording.replies)
    assert untyped and model.invented in run.recording.replies
    assert run.projects_right < run.recorded
    assert run.work_types_right == run.recorded - len(untyped)
    replayed = build_dataset(TYPICAL_DAY, tmp_path / "replayed")
    assert replayed.classify_runs.replayed == run.recorded
    assert replayed.classify_runs.answered_from_key == run.asked - run.recorded
    opened.append(_matches_its_manifest(replayed))


def test_record_replies_keeps_what_it_recorded_when_a_failed_call_ends_the_run(
    recordings: Path,
) -> None:
    class LimitedAfterOne(SometimesWrong):
        def complete(self, request: ModelRequest) -> ModelReply:
            self.calls += 1
            if self.calls > 1:
                raise ModelRateLimited("OpenRouter is rate-limiting calls: Rate limit exceeded")
            return self.key.complete(request)

    run = record_replies(TYPICAL_DAY, LimitedAfterOne(TYPICAL_DAY), model="fake/model")

    assert run.stopped is not None and "ModelRateLimited" in run.stopped
    assert 0 < run.recorded < run.asked
    assert read_recording(recording_path(TYPICAL_DAY)) == run.recording
    assert recorded_lines(run)[-1] == f"  stopped early, rerun to record the rest: {run.stopped}"


def test_record_replies_saves_nothing_when_no_reply_is_valid(recordings: Path) -> None:
    class NeverJson(SometimesWrong):
        def complete(self, request: ModelRequest) -> ModelReply:
            return dataclasses.replace(self.key.complete(request), text=NOT_JSON)

    with pytest.raises(NothingRecorded, match="nothing was recorded"):
        record_replies(TYPICAL_DAY, NeverJson(TYPICAL_DAY), model="fake/model")
    assert not recording_path(TYPICAL_DAY).exists()


def test_dev_record_replies_records_with_the_eval_key_and_prints_how_often_it_matches(
    recordings: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    built: list[tuple[str, str]] = []

    def client(api_key: str, *, model: str) -> ModelClient:
        built.append((api_key, model))
        return AnswerKeyModel(generate_timeline(TYPICAL_DAY))

    monkeypatch.setattr(cli_dev, "OpenRouterClient", client)
    host = FakeHost(keychain={(EVAL_API_KEY_SERVICE, API_KEY_ACCOUNT): EVAL_KEY})

    code = cli.main(["dev", "record-replies", *TYPICAL_DAY_ARGS, "--seed", "1"], host=host)

    profile, *printed = capsys.readouterr().out.splitlines()
    recording = read_recording(recording_path(TYPICAL_DAY))
    assert code == 0 and built == [(EVAL_KEY, MODEL)] and recording is not None
    assert profile.startswith("Profile dev")
    n = len(recording.replies)
    assert printed[0].startswith(
        f"Recorded {n} of {n} windows of developer-typical-day-seed1 from {MODEL} ($"
    )
    assert printed[1:] == [
        f"  recording  {recording_path(TYPICAL_DAY)}",
        f"  project    100% ({n} of {n}) match the answer key",
        f"  work type  100% ({n} of {n}) match the answer key",
    ]


def test_dev_record_replies_without_the_eval_key_fails_before_any_call(
    recordings: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(
        ["dev", "record-replies", *TYPICAL_DAY_ARGS, "--seed", "1", "--model", "other/model"],
        host=FakeHost(),
    )

    assert code != 0
    assert f"dev record-replies failed: {NO_EVAL_API_KEY}" in capsys.readouterr().err
    assert not recordings.exists()


def _record_command(inputs: DatasetInputs) -> str:
    flags = [
        f"--{name} {getattr(inputs, name)}" for name in ("persona", "scenario", "tier", "seed")
    ]
    flags += [
        f"--{name} {getattr(inputs, name)}"
        for name in ("start", "timezone", "heavy")
        if getattr(inputs, name) != getattr(DatasetInputs, name)
    ]
    return f"computer-history dev record-replies {' '.join(flags)}"


def _unrecorded(dataset: CachedDataset, recording: Recording) -> str | None:
    """Why the dataset's build leaves too many windows to the answer key, or None."""
    replayed, answered = replayed_and_answered(dataset.manifest_path)
    asked = replayed + answered
    if asked == 0 or answered / asked <= MAX_UNRECORDED_SHARE:
        return None
    return (
        f"{recording.dataset}: {answered} of {asked} windows ({answered / asked:.0%}) have no"
        f" recorded reply, more than {MAX_UNRECORDED_SHARE:.0%}; record them again with"
        f" `{_record_command(recording.inputs)} --model {recording.model}`"
    )


def test_every_committed_recording_leaves_at_most_a_fifth_of_its_windows_to_the_answer_key() -> (
    None
):
    problems: list[str] = []
    for path in sorted(RECORDINGS_FOLDER.glob("*.json")):
        recording = read_recording(path)
        assert recording is not None and path == recording_path(recording.inputs)
        problem = _unrecorded(cached_dataset(recording.inputs, cache_root()), recording)
        if problem is not None:
            problems.append(problem)

    assert not problems, "\n".join(problems)


def test_a_mostly_unrecorded_dataset_fails_the_gate_naming_the_command_to_rerun(
    plain: Dataset, recordings: Path
) -> None:
    [first, *_] = _labelled(plain.manifest)
    recording = Recording(
        TYPICAL_DAY, "fake/model", {first: RecordedLabel(None, None, 0.9, "Something", ())}
    )
    write_recording(recording)

    problem = _unrecorded(cached_dataset(TYPICAL_DAY, cache_root()), recording)

    assert problem is not None
    assert problem.endswith(
        "record them again with `computer-history dev record-replies --persona developer"
        " --scenario typical --tier day --seed 1 --model fake/model`"
    )
