from __future__ import annotations

import argparse
import dataclasses
import sqlite3
import sys
from collections.abc import Callable, Mapping
from datetime import date
from pathlib import Path

from computer_history.cli.formatting import copy_lines
from computer_history.store import (
    DB_ENV_VAR,
    DatabaseExists,
    DatabaseInUse,
    IntegrityCheckFailed,
    LiveDatabaseRefused,
    Profile,
    backup_database,
    default_db_path,
)
from computer_history.synthetic import (
    DATABASE_NAME,
    HEAVY,
    MANIFEST_NAME,
    PERSONAS,
    SCENARIOS,
    TIERS,
    DatasetInputs,
    OutputExists,
    OutputNotAFolder,
    cache_root,
    live_folders,
    make_dev_database,
)

LABELS = {DATABASE_NAME: "database", MANIFEST_NAME: "manifest"}
REFUSALS = (LiveDatabaseRefused, OutputExists, OutputNotAFolder)
FAILURES = (OSError, ValueError, LookupError, sqlite3.Error, RuntimeError)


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


def _failed(tool: str, exc: Exception) -> int:
    print(f"dev {tool} failed: {type(exc).__name__}: {exc}", file=sys.stderr)
    return 1


def cmd_build_db(args: argparse.Namespace) -> int:
    names = [field.name for field in dataclasses.fields(DatasetInputs)]
    try:
        inputs = DatasetInputs(**{name: getattr(args, name) for name in names if name in args})
    except (ValueError, LookupError) as exc:
        print(f"dev build-db: invalid dataset inputs: {exc}", file=sys.stderr)
        return 2
    try:
        made = make_dev_database(
            inputs,
            args.out,
            cache=cache_root(),
            live=live_folders(args.db_path, args.profile),
            force=args.force,
        )
    except REFUSALS as exc:
        print(f"dev build-db refused: {exc}", file=sys.stderr)
        return 1
    except FAILURES as exc:
        return _failed("build-db", exc)
    described = ", ".join(f"{name}={value}" for name, value in dataclasses.asdict(inputs).items())
    how = "built" if made.dataset.built else "reused from the cache"
    print(f"Dataset {described}")
    print(f"  {how}: {made.dataset.folder}")
    for path in made.copied:
        label = LABELS.get(path.name, path.name + ("/" if path.is_dir() else ""))
        print(f"  {label:<10} {path}")
    return 0


def cmd_snapshot(args: argparse.Namespace) -> int:
    live = default_db_path(Profile.STABLE)
    try:
        copy = backup_database(live, args.database, replace=args.force)
    except DatabaseExists as exc:
        print(f"dev snapshot refused: {exc}; pass --force to replace it", file=sys.stderr)
        return 1
    except DatabaseInUse as exc:
        print(f"dev snapshot refused: {exc}", file=sys.stderr)
        return 1
    except (FileNotFoundError, IntegrityCheckFailed) as exc:
        print(f"dev snapshot failed: {exc}", file=sys.stderr)
        return 1
    except FAILURES as exc:
        return _failed("snapshot", exc)
    print(f"Snapshot of the live database {live}")
    for line in copy_lines(copy):
        print(line)
    return 0


DEV_HANDLERS: Mapping[str, Callable[[argparse.Namespace], int]] = {
    "build-db": cmd_build_db,
    "snapshot": cmd_snapshot,
}
