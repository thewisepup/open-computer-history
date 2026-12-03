from __future__ import annotations

import itertools
import json
import subprocess
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from cli_output import PinNow, RunCli
from fake_host import FakeHost
from fake_model import Label, LabellingModel, batch_windows, malformed
from test_classifier_set_key import typed

from computer_history.classify import (
    API_KEY_ACCOUNT,
    API_KEY_SERVICES,
    ModelCallFailed,
    ModelClient,
    ModelReply,
    ModelRequest,
    ReasoningEffort,
    window_key,
)
from computer_history.classify.prompt import MAX_BATCH_WINDOWS
from computer_history.cli import app as cli_app
from computer_history.cli import dev_eval as cli_dev_eval
from computer_history.model_eval import (
    EVAL_API_KEY_SERVICE,
    FILE_FORMAT,
    FILE_KIND,
    JEV_MODEL,
    MAX_P90_LATENCY_SECONDS,
    MIN_DOMAIN_ACCURACY,
    MIN_VALID_SHARE,
    NO_EVAL_API_KEY,
    PROJECTED_WINDOWS_PER_MONTH,
    RUNS_FOLDER_NAME,
    Gate,
    ModelRun,
    ModelScore,
    WindowFile,
    WindowFileRefused,
    WindowSource,
    eval_folder,
    is_real_window_file,
    read_window_file,
    run_model,
    score_table,
    synthetic_windows_path,
)
from computer_history.store import Profile

REPO = Path(__file__).resolve().parents[2]
EVAL_KEY = "sk-or-v1-" + "a1b2c3d4e5f60718" * 4
CLASSIFIER_KEY = "sk-or-v1-" + "0123456789abcdef" * 4
NOW = datetime(2026, 12, 2, 18, 0, tzinfo=UTC)
DOMAINS = ("research", "sales", "design", "operations")
WINDOWS_PER_DOMAIN = 25
GOOD = "openai/gpt-oss-120b"
BAD = "mistralai/mistral-small"


def synthetic() -> WindowFile:
    return read_window_file(synthetic_windows_path())


class Labels:
    """Each window's label, by the key the model names it with, with its set's facts."""

    def __init__(self, *files: WindowFile) -> None:
        self.by_key = {
            window_key(w.activity.start): (w.label, w.label.project in s.hidden, s.domain)
            for file in files
            for s in file.sets
            for w in s.windows
        }

    def answer(
        self, *, wrong_in: str | None = None, hidden_pick: str | None = None
    ) -> Callable[[str], Label]:
        """A model answering every window as labelled (none for a hidden project, or the
        hidden pick), and none for every window in the wrong domain."""

        def label(window: str) -> Label:
            given, hidden, domain = self.by_key[window]
            project = given.project if given.project is not None else "none"
            if hidden:
                project = hidden_pick or "none"
            if domain == wrong_in:
                project = "none"
            new = (
                {"name": "Something new", "description": "Not listed"} if project == "new" else None
            )
            return {
                "window": window,
                "project": project,
                "new_project": new,
                "confidence": 0.9,
                "summary": "Worked on it",
                "tags": [],
                "work_type": given.work_type or "none",
            }

        return label


class Clients:
    """Stands in for OpenRouterClient in the command, one fake client per model id."""

    def __init__(self, by_model: dict[str, ModelClient]) -> None:
        self.by_model = by_model
        self.built: list[tuple[str, str, ReasoningEffort]] = []

    def __call__(self, api_key: str, *, model: str, reasoning: ReasoningEffort) -> ModelClient:
        self.built.append((api_key, model, reasoning))
        return self.by_model[model]


class Faulty(ModelClient):
    """Answers like the inner model, except the calls whose numbers are scripted."""

    def __init__(self, inner: ModelClient, faults: dict[int, ModelReply | ModelCallFailed]) -> None:
        self.inner = inner
        self.faults = faults
        self.calls = 0

    def complete(self, request: ModelRequest) -> ModelReply:
        self.calls += 1
        fault = self.faults.get(self.calls)
        if isinstance(fault, ModelCallFailed):
            raise fault
        return fault if fault is not None else self.inner.complete(request)


class Ticking:
    """A monotonic clock a slow fake model moves forward."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class Slow(ModelClient):
    def __init__(self, inner: ModelClient, clock: Ticking, seconds: float) -> None:
        self.inner = inner
        self.clock = clock
        self.seconds = seconds

    def complete(self, request: ModelRequest) -> ModelReply:
        self.clock.now += self.seconds
        return self.inner.complete(request)


def score(
    client: ModelClient, *, clock: Callable[[], float] | None = None
) -> tuple[ModelRun, ModelScore]:
    run = run_model([synthetic()], GOOD, client, text_budget=2000, clock=clock or Ticking())
    return run, score_table([run]).scores[0]


def window_document(source: WindowSource, project_label: str | None = "Thesis") -> dict[str, Any]:
    return {
        "kind": FILE_KIND,
        "format": FILE_FORMAT,
        "source": source.value,
        "sets": [
            {
                "domain": "developer",
                "projects": [{"name": "Thesis", "description": "My thesis"}, {"name": "Side gig"}],
                "hidden_projects": ["Side gig"],
                "work_types": [{"name": "coding", "definition": "writing code"}],
                "windows": [
                    {
                        "start": "2026-11-20T17:00:00Z",
                        "attended_seconds": 290,
                        "afk_seconds": 0,
                        "unobserved_seconds": 10,
                        "apps": [
                            {
                                "app": "Code",
                                "seconds": 290,
                                "titles": [["thesis.tex", 290]],
                                "urls": [],
                            }
                        ],
                        "texts": [{"app": "Code", "kind": "window", "text": "Chapter 3"}],
                        "label": {"project": project_label, "work_type": "coding"},
                    }
                ],
            }
        ],
    }


def write_document(path: Path, document: dict[str, Any]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def eval_run(
    run: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    clients: Clients,
    *argv: str,
    keychain: dict[tuple[str, str], str] | None = None,
) -> tuple[int, list[str], str, FakeHost]:
    monkeypatch.setattr(cli_dev_eval, "OpenRouterClient", clients)
    host = FakeHost(
        keychain=keychain
        if keychain is not None
        else {(EVAL_API_KEY_SERVICE, API_KEY_ACCOUNT): EVAL_KEY}
    )
    code, out, err = run(cli_app.CODE_LOCATION, "dev", "eval", "run", *argv, host=host)
    return code, out, err, host


def test_the_committed_synthetic_windows_are_25_labelled_windows_in_each_of_four_domains() -> None:
    file = synthetic()

    assert file.source is WindowSource.SYNTHETIC
    assert Counter(s.domain for s in file.sets for _ in s.windows) == dict.fromkeys(
        DOMAINS, WINDOWS_PER_DOMAIN
    )
    for window_set in file.sets:
        labelled = Counter(w.label.project for w in window_set.windows)
        assert window_set.hidden and all(labelled[name] for name in window_set.hidden)
        assert labelled[None], f"{window_set.domain} has no window that fits no project"
        assert window_set.work_types and window_set.brief


def test_eval_run_scores_each_model_on_the_window_file_and_writes_every_answer(
    run: RunCli, monkeypatch: pytest.MonkeyPatch, dev: Path, pin_now: PinNow
) -> None:
    pin_now(NOW)
    labels = Labels(synthetic())
    good = LabellingModel(labels.answer())
    bad = LabellingModel(labels.answer(wrong_in="sales"))
    clients = Clients({GOOD: good, BAD: bad})

    code, out, err, _ = eval_run(run, monkeypatch, clients, "--model", BAD, "--model", GOOD)

    assert code == 0, err
    assert [model for _, model, _ in clients.built] == [BAD, GOOD]
    assert (
        out[1]
        == "Eval of 2 models on 100 windows from 1 file (text budget 2000 tokens, reasoning low)"
    )
    assert out[4] == "Ranked on 100 synthetic windows (no real windows given)"
    rows = {line.split()[0]: line for line in out[6:8]}
    assert rows[GOOD].endswith("pass")
    assert "100%" in rows[GOOD]
    assert rows[BAD].endswith(f"fails {Gate.DOMAIN_FLOOR.value}")
    assert out[5].split()[0] == "model" and out[6].startswith(GOOD)
    written = Path(out[-1].removeprefix("Answers and scores: "))
    assert written.parent == eval_folder() / RUNS_FOLDER_NAME
    results = json.loads(written.read_text())
    assert [m["model"] for m in results["models"]] == [BAD, GOOD]
    assert all(len(m["answers"]) == 100 for m in results["models"])
    assert results["models"][0]["failed"] == [Gate.DOMAIN_FLOOR.value]


def test_every_model_gets_the_same_batches_without_the_hidden_projects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    file = synthetic()
    labels = Labels(file)
    first, second = LabellingModel(labels.answer()), LabellingModel(labels.answer())

    for model, client in ((GOOD, first), (BAD, second)):
        run_model([file], model, client, text_budget=2000, clock=Ticking())

    asked = [batch_windows(r) for r in first.requests]
    assert asked == [batch_windows(r) for r in second.requests]
    assert sorted(itertools.chain(*asked)) == sorted(labels.by_key)
    assert max(len(batch) for batch in asked) == MAX_BATCH_WINDOWS
    hidden = {name for s in file.sets for name in s.hidden}
    schemas = [json.dumps(r.schema) for r in first.requests]
    systems = [r.messages[0].content for r in first.requests]
    assert not [name for name in hidden for text in schemas + systems if name in text]


def test_the_text_budget_is_an_input_of_the_run() -> None:
    file = synthetic()
    sentence = "Our results indicate that degree heating weeks above 8 predict bleaching"
    generous, starved = LabellingModel(Labels(file).answer()), LabellingModel(Labels(file).answer())

    run_model([file], GOOD, generous, text_budget=8000, clock=Ticking())
    run_model([file], GOOD, starved, text_budget=0, clock=Ticking())

    assert any(sentence in r.messages[1].content for r in generous.requests)
    assert not any(sentence in r.messages[1].content for r in starved.requests)
    assert not any("\n  text: " in r.messages[1].content for r in starved.requests)


def gate_cases() -> list[Any]:
    labels = Labels(synthetic())
    no_endpoint = ModelCallFailed("OpenRouter answered 404: No endpoints found")
    slow_clock = Ticking()
    return [
        pytest.param(LabellingModel(labels.answer()), Ticking(), (), id="passes"),
        pytest.param(
            Faulty(LabellingModel(labels.answer()), {1: malformed()}),
            Ticking(),
            (Gate.VALID,),
            id="valid",
        ),
        pytest.param(
            Faulty(LabellingModel(labels.answer()), dict.fromkeys(range(1, 100), no_endpoint)),
            Ticking(),
            (Gate.VALID, Gate.ROUTED, Gate.DOMAIN_FLOOR),
            id="routed",
        ),
        pytest.param(
            Slow(LabellingModel(labels.answer()), slow_clock, MAX_P90_LATENCY_SECONDS),
            slow_clock,
            (Gate.LATENCY,),
            id="latency",
        ),
        pytest.param(
            LabellingModel(labels.answer(), cost=0.05), Ticking(), (Gate.COST,), id="cost"
        ),
        pytest.param(
            LabellingModel(labels.answer(wrong_in="design")),
            Ticking(),
            (Gate.DOMAIN_FLOOR,),
            id="floor",
        ),
    ]


@pytest.mark.parametrize(("client", "clock", "failed"), gate_cases())
def test_the_gates_and_the_domain_floor_mark_a_failing_model(
    client: ModelClient, clock: Ticking, failed: tuple[Gate, ...]
) -> None:
    _, found = score(client, clock=clock)

    assert found.failed == failed


def test_the_score_table_counts_validity_none_fits_and_projected_cost() -> None:
    labels = Labels(synthetic())
    model = Faulty(
        LabellingModel(labels.answer(hidden_pick="new"), cost=0.001), {2: malformed(cost=0.001)}
    )

    run, found = score(model)

    labelled = [answer for answer in run.answers if answer.label is not None]
    hidden = [answer for answer in run.answers if answer.hidden]
    assert 94 <= len(labelled) < 100
    assert found.valid_share == len(labelled) / 100 < MIN_VALID_SHARE
    assert found.project_accuracy == len(labelled) / 100
    assert found.none_fits == sum(a.label is not None for a in hidden) / len(hidden)
    assert found.monthly_cost_usd == pytest.approx(
        len(run.calls) * 0.001 / 100 * PROJECTED_WINDOWS_PER_MONTH
    )


def test_confidence_that_flags_its_own_mistakes_ranks_first_when_accuracy_ties() -> None:
    labels = Labels(synthetic())
    everything_none = labels.answer(wrong_in=None)

    def unsure_when_wrong(window: str) -> Label:
        answer = everything_none(window) | {"project": "none"}
        given, hidden, _ = labels.by_key[window]
        right = hidden or given.project is None
        return answer | {"confidence": 0.9 if right else 0.2}

    def always_sure(window: str) -> Label:
        return everything_none(window) | {"project": "none"}

    runs = [
        run_model([synthetic()], name, LabellingModel(answer), text_budget=2000, clock=Ticking())
        for name, answer in ((BAD, always_sure), (GOOD, unsure_when_wrong))
    ]
    table = score_table(runs)

    assert [s.model for s in table.scores] == [GOOD, BAD]
    assert table.scores[0].project_accuracy == table.scores[1].project_accuracy
    assert table.scores[0].mistakes_flagged == 1.0
    assert table.scores[1].mistakes_flagged == 0.0


@pytest.mark.parametrize(
    ("hidden_pick", "keep"), [(None, True), ("listed", False)], ids=["keep", "drop"]
)
def test_jev_is_kept_only_close_to_the_best_model_and_saying_none_fits(
    hidden_pick: str | None, keep: bool
) -> None:
    file = synthetic()
    labels = Labels(file)

    def jev_answer(window: str) -> Label:
        answer = labels.answer()(window)
        given, hidden, domain = labels.by_key[window]
        if hidden and hidden_pick:
            listed = next(s for s in file.sets if s.domain == domain).listed()
            return answer | {"project": listed[0].name}
        return answer

    runs: list[ModelRun] = [
        run_model([file], name, LabellingModel(answer), text_budget=2000, clock=Ticking())
        for name, answer in ((GOOD, labels.answer()), (JEV_MODEL, jev_answer))
    ]
    jev = score_table(runs).jev

    assert jev is not None and jev.compared_with == GOOD
    assert jev.keep is keep
    if not keep:
        assert any("none fits" in missed for missed in jev.missed)


def test_real_labelled_windows_are_read_only_from_dev_eval_folder(
    tmp_path: Path, dev: Path
) -> None:
    document = window_document(WindowSource.REAL)
    outside = write_document(tmp_path / "real.json", document)
    inside = write_document(eval_folder() / "real.json", document)

    with pytest.raises(WindowFileRefused, match="read only from"):
        read_window_file(outside)
    found = read_window_file(inside)

    assert eval_folder() == dev / "eval"
    assert found.source is WindowSource.REAL
    assert found.windows() == 1
    assert found.sets[0].listed()[0].name == "Thesis"


def test_real_windows_decide_the_ranking_when_given(
    run: RunCli, monkeypatch: pytest.MonkeyPatch, dev: Path, pin_now: PinNow
) -> None:
    pin_now(NOW)
    real = write_document(eval_folder() / "real.json", window_document(WindowSource.REAL))
    labels = Labels(synthetic(), read_window_file(real))
    clients = Clients({GOOD: LabellingModel(labels.answer())})

    code, out, err, _ = eval_run(
        run, monkeypatch, clients, "--model", GOOD, "--windows", str(real), "--windows", "synthetic"
    )

    assert code == 0, err
    assert "Ranked on 1 real windows; synthetic windows set the domain floor" in out
    floor = f"Domain floor (synthetic project accuracy, at least {MIN_DOMAIN_ACCURACY:.0%}):"
    assert out[out.index(floor) + 1] == (
        f"  {GOOD}: design 100%  operations 100%  research 100%  sales 100%"
    )


def test_a_real_window_file_outside_the_eval_folder_is_refused_before_any_call(
    run: RunCli, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, dev: Path
) -> None:
    real = write_document(tmp_path / "real.json", window_document(WindowSource.REAL))
    clients = Clients({})

    code, _, err, _ = eval_run(run, monkeypatch, clients, "--model", GOOD, "--windows", str(real))

    assert code == 1
    assert f"dev eval failed: {real} holds real labelled windows" in err
    assert clients.built == []


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda d: d.update(kind="manifest"), "not a labelled-window file"),
        (lambda d: d["sets"][0]["windows"][0]["label"].update(project="Wedding"), "not among"),
        (lambda d: d["sets"][0].update(hidden_projects=["Wedding"]), "hidden projects not"),
        (lambda d: d["sets"][0]["windows"][0].update(start="2026-11-20T17:00:00"), "time zone"),
    ],
    ids=["kind", "label", "hidden", "naive-start"],
)
def test_a_malformed_window_file_is_refused_naming_what_is_wrong(
    tmp_path: Path, change: Callable[[dict[str, Any]], None], problem: str
) -> None:
    document = window_document(WindowSource.SYNTHETIC)
    change(document)

    with pytest.raises(WindowFileRefused, match=problem):
        read_window_file(write_document(tmp_path / "windows.json", document))


def test_the_committed_tree_holds_no_real_labelled_windows() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True
    ).stdout.split(b"\0")
    marker = FILE_KIND.encode()
    real = [
        name.decode()
        for name in tracked
        if name
        and (path := REPO / name.decode()).is_file()
        and marker in (content := path.read_bytes())
        and is_real_window_file(content.decode("utf-8", errors="replace"))
    ]

    assert real == []
    assert is_real_window_file(json.dumps(window_document(WindowSource.REAL)))


def test_eval_run_reads_its_own_key_never_the_classifier_key(
    run: RunCli, monkeypatch: pytest.MonkeyPatch, dev: Path, pin_now: PinNow
) -> None:
    pin_now(NOW)
    clients = Clients({GOOD: LabellingModel(Labels(synthetic()).answer())})
    classifier_only = {(API_KEY_SERVICES[Profile.DEV], API_KEY_ACCOUNT): CLASSIFIER_KEY}

    refused, _, err, _ = eval_run(
        run, monkeypatch, clients, "--model", GOOD, keychain=classifier_only
    )
    both = classifier_only | {(EVAL_API_KEY_SERVICE, API_KEY_ACCOUNT): EVAL_KEY}
    code, _, _, _ = eval_run(
        run, monkeypatch, clients, "--model", GOOD, "--reasoning", "medium", keychain=both
    )

    assert refused == 1
    assert f"dev eval failed: {NO_EVAL_API_KEY}" in err
    assert code == 0
    assert clients.built == [(EVAL_KEY, GOOD, ReasoningEffort.MEDIUM)]


def test_eval_set_key_stores_the_key_apart_from_the_classifier_key(
    run: RunCli, monkeypatch: pytest.MonkeyPatch
) -> None:
    prompts = typed(monkeypatch, EVAL_KEY)
    host = FakeHost()

    code, out, err = run(cli_app.CODE_LOCATION, "dev", "eval", "set-key", host=host)

    assert code == 0, err
    assert prompts == [cli_dev_eval.EVAL_KEY_PROMPT]
    assert host.keychain == {(EVAL_API_KEY_SERVICE, API_KEY_ACCOUNT): EVAL_KEY}
    assert out[1:] == [
        f'Stored the eval\'s OpenRouter API key in the Keychain entry "{EVAL_API_KEY_SERVICE}".'
    ]
