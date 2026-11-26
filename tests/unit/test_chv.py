"""chv, the verification driver: a run from up to down through the real CLI, and usage errors."""

from __future__ import annotations

import json

import pytest
from chv_run import Chv, alive

from computer_history.sources.activitywatch import AFK_SOURCE, WINDOW_SOURCE

COMMANDS = "up doctor cli spool-seed spool-ls sql aw-advance watch-start watch-stop down runs help"


def test_a_run_ingests_from_its_fake_activitywatch_and_leaves_nothing_behind(chv: Chv) -> None:
    with chv.up() as run:
        assert run.run_id is not None
        doctor = run.json("doctor", "--json")
        assert doctor["ok"] is True
        assert doctor["checks"] and all(check["ok"] and check["fix"] for check in doctor["checks"])
        assert run("cli", "ingest").returncode == 0
        [row] = run.json("sql", "--json", "SELECT count(*) AS n FROM observations")
        assert row["n"] > 0
        assert run.json("sql", "--json", "SELECT id FROM observations WHERE source = 'none'") == []
        status = run.json("cli", "status", "--json")
        assert status["database"]["path"] == str(chv.state / run.run_id / "history.db")
        assert {source["source"] for source in status["sources"]} >= {WINDOW_SOURCE, AFK_SOURCE}

    assert not (chv.state / run.run_id).exists()
    assert run.aw_pid is not None and not alive(run.aw_pid)
    transcripts = sorted(path.name for path in (chv.evidence / run.run_id).glob("[0-9][0-9]-*"))
    assert transcripts == ["01-ingest.txt", "02-sql.txt", "03-sql.txt", "04-status.txt"]


def test_doctor_fails_with_a_fix_once_the_fake_activitywatch_is_not_the_runs(chv: Chv) -> None:
    with chv.up() as run:
        pid_file = chv.state / str(run.run_id) / "aw.pid"
        pid_file.write_text("1")
        as_json, as_text = run("doctor", "--json"), run("doctor")
        pid_file.write_text(str(run.aw_pid))

    assert as_json.returncode == as_text.returncode == 1
    doctor = json.loads(as_json.stdout)
    assert doctor["ok"] is False
    [failed] = [check for check in doctor["checks"] if not check["ok"]]
    assert failed["check"] == "fake ActivityWatch pid 1 is ours"
    assert "chv down, then chv up again" in failed["fix"]
    assert "FAIL  fake ActivityWatch pid 1 is ours\n" in as_text.stdout


@pytest.mark.parametrize("args", [(), ("help",), ("--help",)], ids=["bare", "help", "--help"])
def test_chv_lists_its_commands(chv: Chv, args: tuple[str, ...]) -> None:
    done = chv(*args)
    assert done.returncode == 0
    for command in COMMANDS.split():
        assert f"\n  {command}" in done.stdout


def test_an_unknown_command_names_the_valid_ones(chv: Chv) -> None:
    done = chv("frobnicate")
    assert done.returncode == 2
    assert f"unknown command 'frobnicate'; the commands are: {COMMANDS}" in done.stderr


def test_a_malformed_dataset_is_refused_before_anything_starts(chv: Chv) -> None:
    done = chv("up", "--dataset", "developer/typical")
    assert done.returncode == 2
    assert "<persona>/<scenario>/<tier>, e.g. developer/typical/day" in done.stderr
    assert "dev build-db --help" in done.stderr
    assert not chv.state.exists()
