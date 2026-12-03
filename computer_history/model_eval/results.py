from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from computer_history.classify import ReasoningEffort, window_key
from computer_history.model_eval.runner import ModelRun, WindowAnswer
from computer_history.model_eval.scores import ModelScore, ScoreTable
from computer_history.model_eval.window_files import WindowFile, eval_folder

RUNS_FOLDER_NAME = "runs"
RUN_FILE_FORMAT = "%Y%m%dT%H%M%SZ"


def write_results(
    runs: Sequence[ModelRun],
    table: ScoreTable,
    *,
    files: Sequence[WindowFile],
    text_budget: int,
    reasoning: ReasoningEffort,
    at: datetime,
) -> Path:
    """Write every model's answers and score into a new file in dev's eval folder, for reading the
    finalists side by side, and return its path."""
    scores = {score.model: score for score in table.scores}
    document = {
        "at": at.astimezone(UTC).isoformat(),
        "files": [str(file.path) for file in files],
        "text_budget": text_budget,
        "reasoning": reasoning.value,
        "ranked_on": table.ranked_on.value,
        "models": [_model(run, scores[run.model]) for run in runs],
    }
    folder = eval_folder() / RUNS_FOLDER_NAME
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{at.astimezone(UTC).strftime(RUN_FILE_FORMAT)}.json"
    path.write_text(json.dumps(document, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _model(run: ModelRun, score: ModelScore) -> dict[str, object]:
    return {
        "model": run.model,
        "failed": [gate.value for gate in score.failed],
        "project_accuracy": score.project_accuracy,
        "work_type_accuracy": score.work_type_accuracy,
        "none_fits": score.none_fits,
        "calibration": score.calibration,
        "mistakes_flagged": score.mistakes_flagged,
        "valid_share": score.valid_share,
        "p90_latency_seconds": score.p90_latency_seconds,
        "reasoning_tokens_per_call": score.reasoning_tokens_per_call,
        "cost_usd": score.cost_usd,
        "monthly_cost_usd": score.monthly_cost_usd,
        "domain_accuracy": dict(score.domain_accuracy),
        "calls": [
            {
                "windows": call.windows,
                "latency_seconds": call.latency_seconds,
                "replied": call.replied,
                "prompt_tokens": call.usage.prompt_tokens if call.usage else None,
                "completion_tokens": call.usage.completion_tokens if call.usage else None,
                "reasoning_tokens": call.usage.reasoning_tokens if call.usage else None,
                "cost_usd": call.usage.cost if call.usage else None,
            }
            for call in run.calls
        ],
        "answers": [_answer(answer) for answer in run.answers],
    }


def _answer(answer: WindowAnswer) -> dict[str, object]:
    label = answer.label
    return {
        "domain": answer.domain,
        "window": window_key(answer.window.activity.start),
        "label": {
            "project": answer.window.label.project,
            "work_type": answer.window.label.work_type,
        },
        "hidden": answer.hidden,
        "pick": answer.pick.value if answer.pick else None,
        "project": answer.project,
        "new_project": label.proposal.name if label and label.proposal else None,
        "work_type": label.work_type if label else None,
        "confidence": label.confidence if label else None,
        "summary": label.summary if label else None,
        "tags": list(label.tags) if label else None,
        "problem": answer.problem,
    }
