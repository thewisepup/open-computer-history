"""chv up --dataset: a run whose database and manifest are a synthetic dataset's."""

from __future__ import annotations

import json
import re

from chv_run import Chv, alive

DATASET = "developer/typical/day"


def test_a_dataset_run_holds_the_manifests_observations_before_any_ingest(chv: Chv) -> None:
    with chv.up("--dataset", DATASET, "--seed", "1") as run:
        state = chv.state / str(run.run_id)
        manifest = json.loads((state / "manifest.json").read_text())
        rows = run.json(
            "sql", "--json", "SELECT source, count(*) AS n FROM observations GROUP BY source"
        )
        status = run.json("cli", "status", "--json")
        run_txt = (chv.evidence / str(run.run_id) / "run.txt").read_text()

    assert {row["source"]: row["n"] for row in rows} == manifest["observations"]
    assert {s["source"]: s["observations"] for s in status["sources"]} == manifest["observations"]
    assert f"dataset:   {DATASET}, seed 1\n" in run_txt
    assert f"manifest:  {state / 'manifest.json'}\n" in run_txt
    evidence = chv.evidence / str(run.run_id)
    assert (evidence / "01-build-db.txt").read_text().count("exit:    0") == 1
    assert json.loads((evidence / "manifest.json").read_text()) == manifest


def test_a_dataset_build_db_refuses_names_its_help_and_leaves_nothing_running(chv: Chv) -> None:
    done = chv("up", "--dataset", "nobody/typical/day")

    assert done.returncode == 2
    assert "dev build-db refused dataset 'nobody/typical/day' (seed 1)" in done.stderr
    assert "dev build-db --help" in done.stderr
    assert list(chv.state.iterdir()) == []
    [run_txt] = chv.evidence.glob("*/run.txt")
    [pid] = re.findall(r"\(pid (\d+)\)", run_txt.read_text())
    assert not alive(int(pid))
