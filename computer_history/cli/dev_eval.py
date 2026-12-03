from __future__ import annotations

import argparse
import time
from collections.abc import Callable, Mapping
from pathlib import Path

from computer_history.classify import (
    DEFAULT_TEXT_BUDGET,
    REASONING_EFFORT,
    OpenRouterClient,
    ReasoningEffort,
)
from computer_history.cli import formatting
from computer_history.cli.classifier import hidden_key
from computer_history.model_eval import (
    JEV_MODEL,
    MIN_DOMAIN_ACCURACY,
    ModelRun,
    ModelScore,
    ScoreTable,
    WindowSource,
    read_window_file,
    require_eval_api_key,
    run_model,
    score_table,
    store_eval_api_key,
    synthetic_windows_path,
    write_results,
)

SYNTHETIC_WINDOWS = "synthetic"
EVAL_KEY_PROMPT = "OpenRouter API key for the model eval (typing is hidden): "
COLUMNS = (
    ("model", 32),
    ("project", 8),
    ("work type", 10),
    ("none fits", 10),
    ("calibration", 12),
    ("flagged", 8),
    ("valid", 6),
    ("p90", 8),
    ("reasoning", 10),
    ("cost", 9),
    ("$/month", 9),
)
MISSING = "-"


def add_eval_commands(evaluation: argparse.ArgumentParser) -> None:
    commands = evaluation.add_subparsers(dest="eval_command", required=True)
    help_text = (
        "Send labelled windows to each model through the classifier's digest, prompt and"
        " client, print the score table with the gates, and write every answer to dev's eval"
        " folder. Calls are paid from the eval's own key, never the classifier's."
    )
    run = commands.add_parser("run", help=help_text, description=help_text)
    run.add_argument(
        "--model",
        action="append",
        required=True,
        help="an OpenRouter model id to score; repeat for each candidate",
    )
    run.add_argument(
        "--windows",
        action="append",
        type=windows_arg,
        help=f"a labelled-window file, or {SYNTHETIC_WINDOWS} for the committed synthetic"
        " windows; repeat for several (default: the synthetic windows). Real labelled windows"
        " are read only from dev's eval folder.",
    )
    run.add_argument(
        "--text-budget",
        type=whole_number,
        default=DEFAULT_TEXT_BUDGET,
        help=f"tokens of captured text per window (default: {DEFAULT_TEXT_BUDGET})",
    )
    run.add_argument(
        "--reasoning",
        choices=[effort.value for effort in ReasoningEffort],
        default=REASONING_EFFORT.value,
        help=f"reasoning effort sent with every call (default: {REASONING_EFFORT.value})",
    )
    help_text = (
        "Prompt for the eval's own OpenRouter API key without echoing it and store it in its"
        " Keychain entry, apart from the classifier's key."
    )
    commands.add_parser("set-key", help=help_text, description=help_text)


def windows_arg(value: str) -> Path:
    return synthetic_windows_path() if value == SYNTHETIC_WINDOWS else Path(value).expanduser()


def whole_number(value: str) -> int:
    if not value.isdigit():
        raise argparse.ArgumentTypeError(f"not a whole number: {value!r}")
    return int(value)


def cmd_eval(args: argparse.Namespace) -> int:
    return EVAL_HANDLERS[args.eval_command](args)


def cmd_eval_run(args: argparse.Namespace) -> int:
    paths: list[Path] = args.windows or [synthetic_windows_path()]
    files = [read_window_file(path) for path in dict.fromkeys(paths)]
    key = require_eval_api_key(args.host)
    models = list(dict.fromkeys(args.model))
    reasoning = ReasoningEffort(args.reasoning)
    windows = sum(file.windows() for file in files)
    print(
        f"Eval of {len(models)} model{'s' if len(models) != 1 else ''} on {windows} windows"
        f" from {len(files)} file{'s' if len(files) != 1 else ''}"
        f" (text budget {args.text_budget} tokens, reasoning {reasoning.value})"
    )
    runs: list[ModelRun] = []
    for model in models:
        client = OpenRouterClient(key, model=model, reasoning=reasoning)
        run = run_model(files, model, client, text_budget=args.text_budget, clock=time.monotonic)
        labelled = sum(answer.label is not None for answer in run.answers)
        cost = sum(call.usage.cost for call in run.calls if call.usage is not None)
        print(
            f"  {model}: {len(run.calls)} calls, {labelled} of {len(run.answers)} windows"
            f" labelled, ${cost:.4f}"
        )
        runs.append(run)
    table = score_table(runs)
    for line in table_lines(table):
        print(line)
    path = write_results(
        runs,
        table,
        files=files,
        text_budget=args.text_budget,
        reasoning=reasoning,
        at=formatting.utc_now(),
    )
    print(f"Answers and scores: {path}")
    return 0


def cmd_eval_set_key(args: argparse.Namespace) -> int:
    service = store_eval_api_key(args.host, hidden_key(EVAL_KEY_PROMPT))
    print(f'Stored the eval\'s OpenRouter API key in the Keychain entry "{service}".')
    return 0


def table_lines(table: ScoreTable) -> list[str]:
    ranked = table.scores[0].ranked_windows if table.scores else 0
    if table.ranked_on is WindowSource.REAL:
        lines = [f"Ranked on {ranked} real windows; synthetic windows set the domain floor"]
    else:
        lines = [f"Ranked on {ranked} synthetic windows (no real windows given)"]
    lines.append(_row([name for name, _ in COLUMNS], "verdict"))
    lines += [_row(_cells(score), _verdict(score)) for score in table.scores]
    floors = [score for score in table.scores if score.domain_accuracy]
    if floors:
        lines.append(
            f"Domain floor (synthetic project accuracy, at least {MIN_DOMAIN_ACCURACY:.0%}):"
        )
        lines += [
            f"  {score.model}: "
            + "  ".join(
                f"{domain} {_percent(share)}" for domain, share in score.domain_accuracy.items()
            )
            for score in floors
        ]
    if table.jev is not None:
        against = f" against {table.jev.compared_with}" if table.jev.compared_with else ""
        verdict = "keep" if table.jev.keep else "drop: " + "; ".join(table.jev.missed)
        lines.append(f"Jev ({JEV_MODEL}){against}: {verdict}")
    return lines


def _cells(score: ModelScore) -> list[str]:
    return [
        score.model,
        _percent(score.project_accuracy),
        _percent(score.work_type_accuracy),
        _percent(score.none_fits),
        MISSING if score.calibration is None else f"{score.calibration:.3f}",
        _percent(score.mistakes_flagged),
        _percent(score.valid_share),
        MISSING if score.p90_latency_seconds is None else f"{score.p90_latency_seconds:.1f}s",
        MISSING
        if score.reasoning_tokens_per_call is None
        else f"{score.reasoning_tokens_per_call:.0f}",
        f"${score.cost_usd:.4f}",
        MISSING if score.monthly_cost_usd is None else f"${score.monthly_cost_usd:.2f}",
    ]


def _verdict(score: ModelScore) -> str:
    if not score.failed:
        return "pass"
    return "fails " + ", ".join(gate.value for gate in score.failed)


def _row(cells: list[str], last: str) -> str:
    return (
        "".join(cell.ljust(width) for cell, (_, width) in zip(cells, COLUMNS, strict=True)) + last
    )


def _percent(share: float | None) -> str:
    return MISSING if share is None else f"{share:.0%}"


EVAL_HANDLERS: Mapping[str, Callable[[argparse.Namespace], int]] = {
    "run": cmd_eval_run,
    "set-key": cmd_eval_set_key,
}
