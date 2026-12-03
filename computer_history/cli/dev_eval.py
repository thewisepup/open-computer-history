from __future__ import annotations

import argparse
import time
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path

from computer_history.classify import (
    DEFAULT_TEXT_BUDGET,
    REASONING_EFFORT,
    OpenRouterClient,
    ReasoningEffort,
)
from computer_history.cli import formatting
from computer_history.cli.db import opened_store
from computer_history.cli.key_prompt import hidden_key
from computer_history.cli.timeline import date_arg
from computer_history.failures import CommandFailed
from computer_history.model_eval import (
    JEV_MODEL,
    MIN_DOMAIN_ACCURACY,
    ModelRun,
    ModelScore,
    ScoreTable,
    read_window_files,
    require_eval_api_key,
    run_eval,
    store_eval_api_key,
    synthetic_windows_path,
)
from computer_history.model_eval.drawing import PRELABEL_MODEL, draw_label_queue
from computer_history.model_eval.review import Queue, open_review, real_windows_path
from computer_history.store import DATABASE_NAME, DB_ENV_VAR, Profile, Purpose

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
DRAWN_WINDOWS = 100
REVIEW_PORT = 8742


class ReviewRefused(CommandFailed):
    """The review page asked of the stable install, which never serves it."""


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
    help_text = (
        "Draw real windows from the dev database's local days at random, pre-label them with"
        f" {PRELABEL_MODEL} (paid from the eval's own key), plant a few wrong pre-labels and"
        " save them as the label queue that dev eval review shows."
    )
    draw = commands.add_parser("draw", help=help_text, description=help_text)
    draw.add_argument(
        "--day",
        action="append",
        required=True,
        type=date_arg,
        help="a local day (YYYY-MM-DD) to draw windows from; repeat for each day",
    )
    draw.add_argument(
        "--windows",
        type=whole_number,
        default=DRAWN_WINDOWS,
        help=f"how many windows to draw (default: {DRAWN_WINDOWS})",
    )
    draw.add_argument(
        "--hide",
        action="append",
        default=[],
        help="a project to leave out of every model's list in the eval; repeat for each",
    )
    draw.add_argument("--seed", type=int, default=0, help="seed for the draw and the plants")
    draw.add_argument(
        "--text-budget",
        type=whole_number,
        default=DEFAULT_TEXT_BUDGET,
        help=f"tokens of captured text per window sent for pre-labels (default:"
        f" {DEFAULT_TEXT_BUDGET})",
    )
    draw.add_argument(
        "--force", action="store_true", help="replace a saved label queue and drop its labels"
    )
    draw.add_argument(
        "--db-path",
        default=argparse.SUPPRESS,
        help=f"database to draw from (default: ${DB_ENV_VAR}, else {DATABASE_NAME} in the dev"
        " folder); never one in the live folder",
    )
    help_text = (
        "Serve the labelling page on 127.0.0.1 for dev's eval folder: label the drawn real"
        " windows, audit the synthetic ones, compare the finalists. Every key is saved."
    )
    review = commands.add_parser("review", help=help_text, description=help_text)
    review.add_argument(
        "--port",
        type=whole_number,
        default=REVIEW_PORT,
        help=f"port on 127.0.0.1 (default: {REVIEW_PORT})",
    )
    review.add_argument(
        "--results",
        type=Path,
        help="the results file whose finalists to compare (default: the newest eval run)",
    )
    review.add_argument(
        "--finalist",
        action="append",
        default=[],
        help="a model to compare; repeat for each (default: up to three that passed every"
        " gate, best first)",
    )


def windows_arg(value: str) -> Path:
    return synthetic_windows_path() if value == SYNTHETIC_WINDOWS else Path(value).expanduser()


def whole_number(value: str) -> int:
    if not value.isdigit():
        raise argparse.ArgumentTypeError(f"not a whole number: {value!r}")
    return int(value)


def cmd_eval(args: argparse.Namespace) -> int:
    return EVAL_HANDLERS[args.eval_command](args)


def cmd_eval_run(args: argparse.Namespace) -> int:
    files = read_window_files(args.windows or [synthetic_windows_path()])
    key = require_eval_api_key(args.host)
    models = list(dict.fromkeys(args.model))
    reasoning = ReasoningEffort(args.reasoning)
    windows = sum(file.windows() for file in files)
    print(
        f"Eval of {len(models)} {formatting.plural('model', len(models))} on {windows} windows"
        f" from {len(files)} {formatting.plural('file', len(files))}"
        f" (text budget {args.text_budget} tokens, reasoning {reasoning.value})"
    )
    report = run_eval(
        files,
        models,
        lambda model: OpenRouterClient(key, model=model, reasoning=reasoning),
        text_budget=args.text_budget,
        reasoning=reasoning,
        at=formatting.utc_now(),
        clock=time.monotonic,
        progress=_print_run,
    )
    for line in table_lines(report.table):
        print(line)
    print(f"Answers and scores: {report.results}")
    return 0


def cmd_eval_draw(args: argparse.Namespace) -> int:
    days: list[date] = args.day
    key = require_eval_api_key(args.host)
    client = OpenRouterClient(key, model=PRELABEL_MODEL, reasoning=REASONING_EFFORT)
    with opened_store(args.database, Purpose.READ) as conn:
        drawn = draw_label_queue(
            conn,
            client,
            days=days,
            count=args.windows,
            hidden=frozenset(args.hide),
            seed=args.seed,
            text_budget=args.text_budget,
            clock=time.monotonic,
            replace_saved=args.force,
        )
    run = drawn.run
    print(
        f"Drew {drawn.windows} {formatting.plural('window', drawn.windows)} from"
        f" {len(set(days))} {formatting.plural('day', len(set(days)))};"
        f" {PRELABEL_MODEL} pre-labelled {run.labelled()} in {len(run.calls)}"
        f" {formatting.plural('call', len(run.calls))} for ${run.cost_usd():.4f}"
    )
    print(f"Planted {drawn.planted} wrong pre-labels. Label queue: {drawn.path}")
    print("Label them with: computer-history dev eval review")
    return 0


def cmd_eval_review(args: argparse.Namespace) -> int:
    if args.profile is not Profile.DEV:
        raise ReviewRefused("the review page serves only dev's eval folder; run it from a checkout")
    from computer_history.review_page import REVIEW_HOST, review_app, serve

    now = formatting.utc_now()
    opened = open_review(results=args.results, finalists=args.finalist, now=now)
    for queue, reason in opened.missing.items():
        print(f"{queue.value} queue: {reason}")
    if opened.reshown:
        print(f"Mixed {opened.reshown} labelled windows back into the label queue to re-check")
    if Queue.LABEL in opened.sessions:
        print(f"Labels are saved to {real_windows_path()}")
    app = review_app(
        opened.sessions,
        opened.missing,
        sitting=now.isoformat(timespec="seconds"),
        clock=formatting.utc_now,
        timer=time.monotonic,
    )
    print(f"Review page: http://{REVIEW_HOST}:{args.port}/ (Ctrl-C stops it)")
    serve(app, args.port)
    return 0


def _print_run(run: ModelRun) -> None:
    print(
        f"  {run.model}: {len(run.calls)} calls, {run.labelled()} of {len(run.answers)} windows"
        f" labelled, ${run.cost_usd():.4f}"
    )


def cmd_eval_set_key(args: argparse.Namespace) -> int:
    service = store_eval_api_key(args.host, hidden_key(EVAL_KEY_PROMPT))
    print(f'Stored the eval\'s OpenRouter API key in the Keychain entry "{service}".')
    return 0


def table_lines(table: ScoreTable) -> list[str]:
    ranked = table.scores[0].ranked_windows if table.scores else 0
    lines = [f"Ranked on {ranked} {table.ranked_on.value} windows"]
    lines.append(_row([name for name, _ in COLUMNS], "verdict"))
    lines += [_row(_cells(score), _verdict(score)) for score in table.scores]
    floors = [score for score in table.scores if score.domain_accuracy]
    if not floors:
        lines.append("Domain floor: not checked, no synthetic windows given")
    else:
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
    "draw": cmd_eval_draw,
    "review": cmd_eval_review,
}
