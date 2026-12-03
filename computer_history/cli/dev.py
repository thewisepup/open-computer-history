from __future__ import annotations

import argparse
import dataclasses
import sys
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path

from computer_history.classify import MODEL, OpenRouterClient
from computer_history.cli.dev_eval import add_eval_commands, cmd_eval
from computer_history.cli.formatting import copy_lines, plural
from computer_history.model_eval import require_eval_api_key
from computer_history.store import (
    DB_ENV_VAR,
    DatabaseExists,
    DatabaseInUse,
    LiveDatabaseRefused,
    Profile,
    default_db_path,
    snapshot_database,
)
from computer_history.synthetic import (
    DATABASE_NAME,
    HEAVY,
    MANIFEST_NAME,
    PERSONAS,
    SCENARIOS,
    TIERS,
    DatasetInputs,
    InvalidDatasetInputs,
    OutputExists,
    OutputNotAFolder,
    RecordedRun,
    make_dev_database,
    record_replies,
)

LABELS = {DATABASE_NAME: "database", MANIFEST_NAME: "manifest"}
REFUSALS = (LiveDatabaseRefused, OutputExists, OutputNotAFolder)


def add_dev_commands(dev: argparse.ArgumentParser) -> None:
    commands = dev.add_subparsers(dest="dev_command", required=True)
    help_text = (
        "Build (or reuse from the dataset cache) a synthetic dataset and copy its database,"
        " manifest and rendered sources into a folder. Never touches the live database."
    )
    build = commands.add_parser("build-db", help=help_text, description=help_text)
    _add_dataset_inputs(build)
    build.add_argument("--out", type=Path, required=True, help="folder to copy the dataset into")
    build.add_argument(
        "--force", action="store_true", help="replace dataset files already in the folder"
    )
    help_text = (
        "Classify a synthetic dataset once with a real model, paid from the eval's own"
        " OpenRouter key, save its labels as the dataset's committed recording, which builds"
        " replay, and print how often they match the answer key."
    )
    record = commands.add_parser("record-replies", help=help_text, description=help_text)
    _add_dataset_inputs(record)
    record.add_argument(
        "--model", default=MODEL, help=f"the OpenRouter model id to record (default: {MODEL})"
    )
    help_text = (
        "Copy the live database into the dev folder's database, reading it without stopping or"
        " locking the stable backend. Copies neither the spool nor the screenshots."
    )
    snapshot = commands.add_parser("snapshot", help=help_text, description=help_text)
    snapshot.add_argument(
        "--db-path",
        default=argparse.SUPPRESS,
        help=f"database to copy into (default: ${DB_ENV_VAR}, else {DATABASE_NAME} in the dev"
        " folder); never one in the live folder",
    )
    snapshot.add_argument(
        "--force", action="store_true", help="replace the database already at that path"
    )
    help_text = (
        "The model eval: run scores models on labelled windows, set-key stores the eval's own"
        " OpenRouter API key."
    )
    add_eval_commands(commands.add_parser("eval", help=help_text, description=help_text))


def _add_dataset_inputs(build: argparse.ArgumentParser) -> None:
    for name, known in (("persona", PERSONAS), ("scenario", SCENARIOS), ("tier", TIERS)):
        build.add_argument(f"--{name}", choices=list(known), required=True, help=f"dataset {name}")
    build.add_argument("--seed", type=int, required=True, help="dataset seed")
    build.add_argument(
        "--start",
        type=date.fromisoformat,
        default=argparse.SUPPRESS,
        help=f"dataset start (default: {DatasetInputs.start})",
    )
    build.add_argument(
        "--timezone",
        default=argparse.SUPPRESS,
        help=f"dataset timezone (default: {DatasetInputs.timezone})",
    )
    build.add_argument(
        "--heavy",
        type=float,
        nargs="?",
        const=HEAVY,
        default=argparse.SUPPRESS,
        help=f"dataset heavy (default: {DatasetInputs.heavy}); --heavy alone means {HEAVY}",
    )


def cmd_dev(args: argparse.Namespace) -> int:
    return DEV_HANDLERS[args.dev_command](args)


def _dataset_inputs(args: argparse.Namespace) -> DatasetInputs:
    names = [field.name for field in dataclasses.fields(DatasetInputs)]
    return DatasetInputs(**{name: getattr(args, name) for name in names if name in args})


def cmd_build_db(args: argparse.Namespace) -> int:
    try:
        inputs = _dataset_inputs(args)
    except InvalidDatasetInputs as exc:
        print(f"dev build-db: invalid dataset inputs: {exc}", file=sys.stderr)
        return exc.exit_code
    try:
        made = make_dev_database(
            inputs, args.out, explicit_db=args.db_path, profile=args.profile, force=args.force
        )
    except REFUSALS as exc:
        print(f"dev build-db refused: {exc}", file=sys.stderr)
        return 1
    described = ", ".join(f"{name}={value}" for name, value in dataclasses.asdict(inputs).items())
    how = "built" if made.dataset.built else "reused from the cache"
    print(f"Dataset {described}")
    print(f"  {how}: {made.dataset.folder}")
    for path in made.copied:
        label = LABELS.get(path.name, path.name + ("/" if path.is_dir() else ""))
        print(f"  {label:<10} {path}")
    print(
        f"  {made.replayed} windows replayed from a recording,"
        f" {made.answered_from_key} answered from the answer key"
    )
    return 0


def cmd_record_replies(args: argparse.Namespace) -> int:
    try:
        inputs = _dataset_inputs(args)
    except InvalidDatasetInputs as exc:
        print(f"dev record-replies: invalid dataset inputs: {exc}", file=sys.stderr)
        return exc.exit_code
    key = require_eval_api_key(args.host)
    run = record_replies(inputs, OpenRouterClient(key, model=args.model), model=args.model)
    for line in recorded_lines(run):
        print(line)
    return 0 if run.stopped is None else 1


def recorded_lines(run: RecordedRun) -> list[str]:
    recording, recorded = run.recording, run.recorded
    unrecorded = run.asked - recorded
    lines = [
        f"Recorded {recorded} of {run.asked} windows of {recording.dataset} from"
        f" {recording.model} (${run.cost:.4f})",
        f"  recording  {run.path}",
        f"  project    {run.projects_right / recorded:.0%} ({run.projects_right} of {recorded})"
        " match the answer key",
        f"  work type  {run.work_types_right / recorded:.0%} ({run.work_types_right} of"
        f" {recorded}) match the answer key",
    ]
    if unrecorded:
        lines.append(
            f"  {unrecorded} {plural('window', unrecorded)} got no valid label and"
            " stay on the answer key"
        )
    if run.stopped is not None:
        lines.append(f"  stopped early, rerun to record the rest: {run.stopped}")
    return lines


def cmd_snapshot(args: argparse.Namespace) -> int:
    live = default_db_path(Profile.STABLE)
    try:
        copy = snapshot_database(live, args.database, replace=args.force)
    except DatabaseExists as exc:
        print(f"dev snapshot refused: {exc}; pass --force to replace it", file=sys.stderr)
        return 1
    except DatabaseInUse as exc:
        print(f"dev snapshot refused: {exc}", file=sys.stderr)
        return 1
    print(f"Snapshot of the live database {live}")
    for line in copy_lines(copy):
        print(line)
    return 0


DEV_HANDLERS: Mapping[str, Callable[[argparse.Namespace], int]] = {
    "build-db": cmd_build_db,
    "record-replies": cmd_record_replies,
    "snapshot": cmd_snapshot,
    "eval": cmd_eval,
}
