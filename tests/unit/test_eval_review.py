from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from typing import Any

import pytest
from classify_history import History, add_project
from cli_output import RunCli
from fake_host import FakeHost
from fake_model import LabellingModel, label
from fastapi.testclient import TestClient

from computer_history.classify import (
    API_KEY_ACCOUNT,
    AppTime,
    CapturedText,
    ModelClient,
    ReasoningEffort,
    TextKind,
    WindowActivity,
)
from computer_history.cli import app as cli_app
from computer_history.cli import dev_eval as cli_dev_eval
from computer_history.model_eval import EVAL_API_KEY_SERVICE, read_window_file
from computer_history.model_eval.drawing import PRELABEL_MODEL, REAL_DOMAIN
from computer_history.model_eval.review import (
    PLANTED_SHARE,
    RESHOWN_WINDOWS,
    Queue,
    ReviewSession,
    label_session,
    open_review,
    read_session,
    real_windows_path,
    session_path,
    write_session,
)
from computer_history.model_eval.window_files import (
    LabelledWindow,
    WindowLabel,
    WindowSet,
)
from computer_history.review_page import KEYMAP, REVIEW_HOST, review_app
from computer_history.review_page import app as review_page_app
from computer_history.store import INSTALL_MARKER_NAME, VERSIONS_FOLDER_NAME, Profile, data_folder
from computer_history.store.classification import (
    CLASSIFICATION_WINDOW,
    ActiveWorkType,
    ListedProject,
    ProjectStatus,
)

NOW = datetime(2026, 11, 18, 12, 0, tzinfo=UTC)
START = datetime(2026, 11, 17, 18, 0, tzinfo=UTC)
EVAL_KEY = "sk-or-v1-" + "fedcba9876543210" * 4
SUGGESTED = WindowLabel("Thesis", "coding")


def window(n: int, *, title: str = "main.py", text: str = "Chapter 3") -> LabelledWindow:
    start = START + n * CLASSIFICATION_WINDOW
    app = AppTime("Code", 290, ((title, 290),), ())
    return LabelledWindow(
        WindowActivity(start, 290, 0, 10, (app,), None, ()),
        (CapturedText(start, "Code", TextKind.WINDOW, text),),
        WindowLabel(None, None),
        "",
    )


def real_set(windows: list[LabelledWindow]) -> WindowSet:
    return WindowSet(
        domain=REAL_DOMAIN,
        brief="",
        projects=(
            ListedProject(1, "Thesis", None, ProjectStatus.CONFIRMED, False),
            ListedProject(2, "Wedding", None, ProjectStatus.CONFIRMED, False),
        ),
        hidden=frozenset({"Wedding"}),
        work_types=(
            ActiveWorkType(1, "coding", "writing code"),
            ActiveWorkType(2, "email", "mail"),
        ),
        windows=tuple(windows),
    )


def saved_label_queue(windows: list[LabelledWindow]) -> ReviewSession:
    session = label_session(
        real_set(windows), {w.activity.start: SUGGESTED for w in windows}, seed=0
    )
    write_session(session)
    return session


class Timer:
    """A monotonic clock that moves four seconds each time it is read."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        self.now += 4.0
        return self.now


def page(*, now: datetime = NOW, host: str = REVIEW_HOST) -> TestClient:
    opened = open_review(profile=Profile.DEV, results=None, finalists=[], now=now)
    app = review_app(
        opened.sessions,
        opened.missing,
        sitting=now.isoformat(),
        clock=lambda: now,
        timer=Timer(),
    )
    return TestClient(app, base_url=f"http://{host}")


def press(client: TestClient, queue: Queue, action: str, **body: Any) -> dict[str, Any]:
    response = client.post(f"/{queue.value}/key", json={"action": action, **body})
    found: dict[str, Any] = response.json()
    assert response.status_code == 200, found
    return found


def saved(queue: Queue) -> ReviewSession:
    return read_session(session_path(queue))


class PrelabelClient:
    """Stands in for OpenRouterClient in the command, recording the key and model it was built
    with."""

    def __init__(self, model: ModelClient) -> None:
        self.model = model
        self.built: list[tuple[str, str, ReasoningEffort]] = []

    def __call__(self, api_key: str, *, model: str, reasoning: ReasoningEffort) -> ModelClient:
        self.built.append((api_key, model, reasoning))
        return self.model


def draw(
    run: RunCli,
    monkeypatch: pytest.MonkeyPatch,
    client: PrelabelClient,
    *argv: str,
) -> tuple[int, list[str], str]:
    monkeypatch.setattr(cli_dev_eval, "OpenRouterClient", client)
    host = FakeHost(keychain={(EVAL_API_KEY_SERVICE, API_KEY_ACCOUNT): EVAL_KEY})
    return run(cli_app.CODE_LOCATION, "dev", "eval", "draw", *argv, host=host)


@pytest.fixture
def history(conn: sqlite3.Connection, local_zone: Callable[[str], None], home: Path) -> History:
    local_zone("UTC")
    add_project(conn, "Thesis")
    add_project(conn, "Wedding")
    history = History(conn, START)
    history.active(0, 30, "Code", "thesis.tex")
    history.window_text(1, "Chapter 3", "Code", "thesis.tex")
    history.window_text(2, " \n", "Code", "thesis.tex")
    conn.commit()
    return history


def test_draw_pre_labels_real_windows_with_the_eval_key_and_plants_a_wrong_one(
    run: RunCli, monkeypatch: pytest.MonkeyPatch, history: History, db_path: Path
) -> None:
    client = PrelabelClient(LabellingModel(lambda w: label(w, "Thesis")))

    code, out, err = draw(
        run, monkeypatch, client, "--day", "2026-11-17", "--db-path", str(db_path)
    )

    assert code == 0, err
    assert [(key, model) for key, model, _ in client.built] == [(EVAL_KEY, PRELABEL_MODEL)]
    assert out[1].startswith(f"Drew 6 windows from 1 day; {PRELABEL_MODEL} pre-labelled 6 in 1")
    assert out[2].startswith("Planted 1 wrong pre-labels.")
    session = saved(Queue.LABEL)
    assert [item.window for item in session.items] == [history.key(m) for m in range(0, 30, 5)]
    assert sorted((item.planted, item.shown.project) for item in session.items) == [
        *[(False, "Thesis")] * 5,
        (True, "Wedding"),
    ]
    assert [c.text for c in session.window(0).captures] == ["Chapter 3"]
    assert read_window_file(real_windows_path()).windows() == 0


def test_draw_refuses_to_drop_a_saved_label_queue_without_force_and_spends_nothing(
    run: RunCli, monkeypatch: pytest.MonkeyPatch, history: History, db_path: Path
) -> None:
    saved_label_queue([window(0)])
    model = LabellingModel()

    code, _, err = draw(
        run, monkeypatch, PrelabelClient(model), "--day", "2026-11-17", "--db-path", str(db_path)
    )

    assert code == 1
    assert "already holds a label queue; pass --force" in err
    assert model.requests == []


def test_draw_refuses_a_database_in_the_live_folder(
    run: RunCli, monkeypatch: pytest.MonkeyPatch, live: Path
) -> None:
    model = LabellingModel()

    code, _, err = draw(
        run,
        monkeypatch,
        PrelabelClient(model),
        "--day",
        "2026-11-17",
        "--db-path",
        str(live / "history.db"),
    )

    assert code != 0
    assert "live data folder" in err
    assert model.requests == []


def test_review_serves_on_the_loopback_address_only(
    run: RunCli, monkeypatch: pytest.MonkeyPatch, home: Path
) -> None:
    served: list[dict[str, Any]] = []
    monkeypatch.setattr(
        review_page_app.uvicorn, "run", lambda app, **options: served.append(options)
    )

    code, out, err = run(cli_app.CODE_LOCATION, "dev", "eval", "review", "--port", "9100")

    assert code == 0, err
    assert [(o["host"], o["port"]) for o in served] == [("127.0.0.1", 9100)]
    assert out[-1] == "Review page: http://127.0.0.1:9100/ (Ctrl-C stops it)"
    assert "label queue: no real windows drawn yet: run computer-history dev eval draw" in out


def test_review_refuses_the_stable_install(
    run: RunCli, monkeypatch: pytest.MonkeyPatch, live: Path
) -> None:
    version = live / VERSIONS_FOLDER_NAME / "abc123"
    code_location = version / "venv" / "computer_history"
    code_location.mkdir(parents=True)
    (version / INSTALL_MARKER_NAME).write_text("", encoding="utf-8")
    monkeypatch.setattr(review_page_app.uvicorn, "run", pytest.fail)

    code, _, err = run(code_location, "dev", "eval", "review")

    assert code == 1
    assert "serves only dev's eval folder" in err


def test_review_refuses_an_eval_folder_that_leads_into_the_live_folder(
    run: RunCli, monkeypatch: pytest.MonkeyPatch, live: Path
) -> None:
    (live / "eval").mkdir()
    dev = data_folder(Profile.DEV)
    dev.mkdir(parents=True)
    (dev / "eval").symlink_to(live / "eval")
    monkeypatch.setattr(review_page_app.uvicorn, "run", pytest.fail)

    code, _, err = run(cli_app.CODE_LOCATION, "dev", "eval", "review")

    assert code == 1
    assert "holds the live database or spool" in err
    assert list((live / "eval").iterdir()) == []


def test_requests_addressed_to_another_host_are_refused(home: Path) -> None:
    saved_label_queue([window(0)])

    response = page(host="rebound.test").get("/label")

    assert response.status_code == 400


def test_a_key_sent_without_a_json_content_type_is_refused(home: Path) -> None:
    saved_label_queue([window(0)])
    client = page()

    untyped = client.post("/label/key", content=b'{"action": "accept"}')
    form = client.post("/label/key", data={"action": "accept"})

    assert (untyped.status_code, form.status_code) == (422, 422)
    assert saved(Queue.LABEL).answers == {}


def test_every_key_saves_and_a_new_page_resumes_where_it_stopped(home: Path) -> None:
    saved_label_queue([window(n) for n in range(3)])
    client = page()

    press(client, Queue.LABEL, "accept")
    press(client, Queue.LABEL, "step", field="work_type", delta=1)

    assert saved(Queue.LABEL).position == 1
    assert saved(Queue.LABEL).answers[1].work_type == "email"
    html = page().get("/label").text
    assert "window 2 of 3" in html
    assert 'class="value">email</span> (suggested: coding)' in html
    labelled = read_window_file(real_windows_path())
    assert [(w.label.project, w.label.work_type) for s in labelled.sets for w in s.windows] == [
        ("Thesis", "coding")
    ]
    assert labelled.sets[0].hidden == frozenset({"Wedding"})


def test_keys_set_fields_copy_the_previous_value_flag_note_and_undo(home: Path) -> None:
    saved_label_queue([window(0), window(1, title="notes.md")])
    client = page()
    press(client, Queue.LABEL, "set", field="project", value="Garden")
    press(client, Queue.LABEL, "accept")

    press(client, Queue.LABEL, "previous", field="project")
    press(client, Queue.LABEL, "unsure")
    press(client, Queue.LABEL, "note", value="  half email  ")
    second = saved(Queue.LABEL).answers[1]
    press(client, Queue.LABEL, "undo")

    assert (second.project, second.unsure, second.note) == ("Garden", True, "half email")
    assert saved(Queue.LABEL).answers[1].note == ""
    press(client, Queue.LABEL, "undo")
    press(client, Queue.LABEL, "undo")
    press(client, Queue.LABEL, "undo")
    assert saved(Queue.LABEL).position == 0
    assert saved(Queue.LABEL).answers[0].accepted is False
    refused = client.post("/label/key", json={"action": "set", "field": "work_type", "value": "x"})
    assert (refused.status_code, refused.json()) == (409, {"error": "no work type named 'x'"})


def test_a_project_typed_in_review_joins_the_labelled_file(home: Path) -> None:
    saved_label_queue([window(0)])
    client = page()

    press(client, Queue.LABEL, "set", field="project", value="Garden")
    press(client, Queue.LABEL, "accept")

    labelled = read_window_file(real_windows_path())
    assert [p.name for p in labelled.sets[0].projects] == ["Thesis", "Wedding", "Garden"]
    assert labelled.sets[0].windows[0].label == WindowLabel("Garden", "coding")


def test_shift_space_accepts_the_run_of_alike_windows_and_stops_at_a_different_one(
    home: Path,
) -> None:
    session = saved_label_queue([window(0), window(1), window(2, title="mail"), window(3)])
    session.items[:] = [replace(item, shown=SUGGESTED, planted=False) for item in session.items]
    write_session(session)
    client = page()

    html = client.get("/label").text
    press(client, Queue.LABEL, "set", field="project", value="wedding")
    press(client, Queue.LABEL, "accept-run")

    after = saved(Queue.LABEL)
    assert "run of 2 alike" in html
    assert after.position == 2
    assert [(after.answers[i].accepted, after.answers[i].project) for i in range(2)] == [
        (True, "Wedding"),
        (True, "Wedding"),
    ]
    assert [after.answers[i].seconds for i in range(2)] == [4.0, 4.0]
    assert 2 not in after.answers


def test_planted_misses_and_reshown_disagreement_are_reported_when_the_queue_ends(
    home: Path,
) -> None:
    windows = [window(n, title=f"file{n}") for n in range(40)]
    session = saved_label_queue(windows)
    planted = sum(item.planted for item in session.items)
    assert planted == round(len(windows) * PLANTED_SHARE) == 2
    client = page()
    html = ""
    for _ in windows:
        html = press(client, Queue.LABEL, "accept")["html"]

    assert "caught 0 of 2 planted wrong labels" in html
    assert "missed more than 1: re-check windows 1–40" in html

    later = page(now=NOW + timedelta(days=2))
    assert len(saved(Queue.LABEL).order) == len(windows) + RESHOWN_WINDOWS
    press(later, Queue.LABEL, "set", field="project", value="Wedding")
    press(later, Queue.LABEL, "accept")
    for _ in range(RESHOWN_WINDOWS - 1):
        html = press(later, Queue.LABEL, "accept")["html"]

    assert f"Re-shown windows: {RESHOWN_WINDOWS} labelled again, 1 disagreed" in html
    assert "fuzzy" not in html
    assert read_window_file(real_windows_path()).windows() == len(windows) - planted


def test_audit_marks_default_to_ok_or_wrong_label_and_keys_pick_the_others(home: Path) -> None:
    client = page()

    press(client, Queue.AUDIT, "mark", number=3)
    press(client, Queue.AUDIT, "accept")
    press(client, Queue.AUDIT, "accept")
    press(client, Queue.AUDIT, "step", field="project", delta=1)
    html = press(client, Queue.AUDIT, "accept")["html"]

    marks = [saved(Queue.AUDIT).answers[i].mark for i in range(3)]
    assert [m.value if m else None for m in marks] == ["unrealistic", "ok", "wrong label"]
    assert "ok: 1, wrong label: 1, unrealistic: 1, gives it away: 0" in html


def test_compare_shows_the_finalists_answers_where_they_differ_and_tallies_picks(
    home: Path,
) -> None:
    synthetic = read_window_file(cli_dev_eval.synthetic_windows_path())
    first = synthetic.sets[0]
    keys = [w.activity.start.isoformat().replace("+00:00", "Z") for w in first.windows[:2]]
    results = data_folder(Profile.DEV) / "eval" / "runs" / "20261118T120000Z.json"
    results.parent.mkdir(parents=True)

    def model(name: str, accuracy: float, projects: list[str]) -> dict[str, Any]:
        return {
            "model": name,
            "failed": [],
            "project_accuracy": accuracy,
            "work_type_accuracy": 0.5,
            "cost_usd": 0.01,
            "answers": [
                {
                    "domain": first.domain,
                    "window": key,
                    "project": project,
                    "new_project": None,
                    "work_type": None,
                    "confidence": 0.8,
                    "summary": f"{name} says {project}",
                    "problem": None,
                }
                for key, project in zip(keys, projects, strict=True)
            ],
        }

    document = {
        "files": [str(synthetic.path)],
        "models": [
            model("a/one", 0.9, [first.projects[0].name, first.projects[1].name]),
            model("b/two", 0.8, [first.projects[0].name, first.projects[0].name]),
        ],
    }
    results.write_text(json.dumps(document), encoding="utf-8")
    client = page()

    html = client.get("/compare").text
    compared = read_session(session_path(Queue.COMPARE, results.stem))
    option = [o.model for o in compared.items[0].options].index("b/two") + 1
    done = press(client, Queue.COMPARE, "mark", number=option)
    done = press(client, Queue.COMPARE, "accept")["html"]

    assert [item.window for item in compared.items] == [keys[1]]
    assert "b/two says" in html
    assert "Picks: b/two: 1" in done


def test_a_queue_rewritten_by_another_command_refuses_keys_instead_of_overwriting_it(
    home: Path,
) -> None:
    saved_label_queue([window(0)])
    client = page()
    saved_label_queue([window(0), window(1)])

    refused = client.post("/label/key", json={"action": "accept"})

    assert refused.status_code == 409
    assert "rewritten by another command" in refused.json()["error"]
    assert len(saved(Queue.LABEL).items) == 2


def test_a_broken_results_file_leaves_the_other_queues_open(home: Path) -> None:
    saved_label_queue([window(0)])
    runs = data_folder(Profile.DEV) / "eval" / "runs"
    runs.mkdir(parents=True)
    (runs / "20261118T120000Z.json").write_text("", encoding="utf-8")

    index = page().get("/").text

    assert "could not read the results file" in index
    assert 'href="/label"' in index
    assert 'href="/audit"' in index


def test_the_page_lists_every_key_and_escapes_captured_text(home: Path) -> None:
    saved_label_queue([window(0, text="<script>alert(1)</script>")])
    client = page()

    index = client.get("/").text
    queue = client.get("/label").text
    script = client.get("/review.js")

    assert all(escape(binding.help) in index for binding in KEYMAP)
    assert "<script>alert(1)</script>" not in queue
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in queue
    assert script.headers["content-type"].startswith("text/javascript")
    assert all(f'"{binding.command.value}"' in script.text for binding in KEYMAP)
    assert client.get("/nothing").status_code == 404
