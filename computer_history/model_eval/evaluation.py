from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from computer_history.classify import ModelClient, ReasoningEffort
from computer_history.model_eval.results import new_results_file, write_results
from computer_history.model_eval.runner import ModelRun, run_model
from computer_history.model_eval.scores import ScoreTable, score_table
from computer_history.model_eval.window_files import WindowFile


@dataclass(frozen=True)
class EvalReport:
    """Every model's run, the score table over them, and the file their answers were written to."""

    runs: tuple[ModelRun, ...]
    table: ScoreTable
    results: Path


def run_eval(
    files: Sequence[WindowFile],
    models: Sequence[str],
    client_for: Callable[[str], ModelClient],
    *,
    text_budget: int,
    reasoning: ReasoningEffort,
    at: datetime,
    clock: Callable[[], float],
    progress: Callable[[ModelRun], None],
) -> EvalReport:
    """Run each model once over the files, rewriting the results file after each so a stopped
    eval keeps the runs it paid for, then score them all."""
    path = new_results_file(at)
    runs: list[ModelRun] = []
    for model in dict.fromkeys(models):
        runs.append(
            run_model(files, model, client_for(model), text_budget=text_budget, clock=clock)
        )
        write_results(
            path,
            runs,
            score_table(runs),
            files=files,
            text_budget=text_budget,
            reasoning=reasoning,
            at=at,
        )
        progress(runs[-1])
    return EvalReport(tuple(runs), score_table(runs), path)
