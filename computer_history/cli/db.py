from __future__ import annotations

import argparse
import sqlite3
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from computer_history.store import (
    DATABASE_NAME,
    DB_ENV_VAR,
    DEV_FOLDER_NAME,
    LIVE_FOLDER_NAME,
    OpenedStore,
    Purpose,
    StoreState,
    open_store,
)

DB_PATH_HELP = (
    f"SQLite database path (default: ${DB_ENV_VAR}, else {DATABASE_NAME} in the profile's"
    f" data folder: ~/Library/Application Support/{DEV_FOLDER_NAME}/ for dev,"
    f" {LIVE_FOLDER_NAME}/ for stable). For dev snapshot it is where the copy goes, always"
    " dev's database whichever profile runs"
)


def db_path_after_command() -> argparse.ArgumentParser:
    """A parent parser taking --db-path after a command's name, without overriding one given
    before it."""
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("--db-path", default=argparse.SUPPRESS, help=DB_PATH_HELP)
    return parent


class StoreUnavailable(Exception):
    """The command's database could not be opened; cli/app.py prints why."""

    def __init__(self, store: OpenedStore) -> None:
        super().__init__(str(store.path))
        self.store = store


@contextmanager
def opened_store(database: Path, purpose: Purpose) -> Generator[sqlite3.Connection]:
    """The database's connection for the block, closed after it, raising StoreUnavailable when
    it cannot be opened."""
    store = open_store(database, purpose)
    if store.conn is None:
        raise StoreUnavailable(store)
    with store:
        yield store.conn


def store_unavailable(store: OpenedStore) -> int:
    print(_unavailable_reason(store), file=sys.stderr)
    if store.state is StoreState.BUSY:
        print(db_busy_hint(store.path), file=sys.stderr)
    return 1


def _unavailable_reason(store: OpenedStore) -> str:
    match store.state:
        case StoreState.MISSING:
            return f"no database at {store.path}; run `computer-history ingest` first"
        case StoreState.OUTDATED:
            return f"cannot read {store.path}: {outdated_note(store)}"
        case StoreState.NEWER:
            return (
                f"cannot use {store.path}: schema v{store.version} is newer than this CLI"
                f" understands (v{store.supported}); upgrade computer-history"
            )
        case StoreState.BUSY | StoreState.UNREADABLE:
            return f"cannot open {store.path}: {store.error}"
        case StoreState.READY:
            raise ValueError(f"{store.path} is ready")


def outdated_note(store: OpenedStore) -> str:
    return (
        f"this CLI uses schema v{store.supported}; `computer-history ingest` will migrate"
        " the database"
    )


def db_busy_hint(db_path: Path) -> str:
    return f"Is another process writing to {db_path}? Try again shortly."
