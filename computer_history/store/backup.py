from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from computer_history.failures import LIBRARY_FAILURES, CommandFailed, named
from computer_history.store import db
from computer_history.store.paths import SHARED_MEMORY_SUFFIX, existing_database_files, sidecars

PARTIAL_SUFFIX = ".partial"
REPLACED_SUFFIX = ".replaced"


class DatabaseExists(FileExistsError):
    pass


class DatabaseInUse(RuntimeError):
    pass


class IntegrityCheckFailed(CommandFailed, RuntimeError):
    pass


class SnapshotFailed(CommandFailed):
    pass


@dataclass(frozen=True)
class DatabaseCopy:
    target: Path
    schema: int
    size: int


@dataclass(frozen=True)
class RestoredCopy:
    copy: DatabaseCopy
    aside: Path | None


def backup_database(source: Path, target: Path, *, replace: bool = False) -> DatabaseCopy:
    """Copy source's committed contents into target, checking integrity before it takes target's
    place.
    """
    if not source.is_file():
        raise FileNotFoundError(f"no database at {source}")
    _refuse_existing(target, replace)
    with _partial_beside(target) as partial:
        schema = _copy(source, partial)
        if replace:
            _swap_in(partial, target)
        else:
            _link_in(partial, target)
    return DatabaseCopy(target, schema, target.stat().st_size)


def snapshot_database(source: Path, target: Path, *, replace: bool) -> DatabaseCopy:
    """Copy the live database into the dev one."""
    try:
        return backup_database(source, target, replace=replace)
    except (DatabaseExists, DatabaseInUse, IntegrityCheckFailed):
        raise
    except FileNotFoundError as exc:
        raise SnapshotFailed(str(exc)) from exc
    except LIBRARY_FAILURES as exc:
        raise SnapshotFailed(named(exc)) from exc


def restore_database(source: Path, target: Path, aside: Path) -> RestoredCopy:
    """Copy source beside target and check it, then swap it into target's place, keeping the
    database there at aside.
    """
    if not source.is_file():
        raise FileNotFoundError(f"no database at {source}")
    if existing_database_files(aside):
        raise DatabaseExists(f"{aside.parent} already holds {aside.name}")
    with _held(target, fold_wal=True):
        pass
    if target.exists() or target.is_symlink():
        aside.parent.mkdir(parents=True, exist_ok=True)
    with _partial_beside(target) as partial:
        schema = _copy(source, partial)
        kept = _replace_keeping(partial, target, aside)
    copy = DatabaseCopy(target, schema, target.stat().st_size)
    return RestoredCopy(copy, aside if kept else None)


def _replace_keeping(partial: Path, target: Path, aside: Path) -> bool:
    with _held(target):
        present = target.exists() or target.is_symlink()
        moved: list[tuple[Path, Path]] = []
        linked = False
        try:
            if present:
                aside.parent.mkdir(parents=True, exist_ok=True)
            for journal, aside_journal in zip(sidecars(target), sidecars(aside), strict=True):
                if not (journal.exists() or journal.is_symlink()):
                    continue
                if present and not journal.name.endswith(SHARED_MEMORY_SUFFIX):
                    journal.rename(aside_journal)
                    moved.append((journal, aside_journal))
                else:
                    journal.unlink()
            if not present:
                _link_in(partial, target)
                return False
            os.link(target, aside, follow_symlinks=False)
            linked = True
            os.replace(partial, target)
        except BaseException:
            if linked:
                aside.unlink(missing_ok=True)
            for path, to in reversed(moved):
                to.rename(path)
            raise
    return True


@contextmanager
def _partial_beside(target: Path) -> Generator[Path]:
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=PARTIAL_SUFFIX, dir=target.parent
    )
    os.close(handle)
    partial = Path(name)
    try:
        yield partial
    finally:
        for path in (partial, *sidecars(partial)):
            path.unlink(missing_ok=True)


def _refuse_existing(target: Path, replace: bool) -> None:
    in_the_way = existing_database_files(target)
    if not in_the_way:
        return
    if not replace:
        names = ", ".join(path.name for path in in_the_way)
        raise DatabaseExists(f"{target.parent} already holds {names}")
    _refuse_in_use(target)


def _refuse_in_use(target: Path) -> None:
    with _held(target):
        pass


@contextmanager
def _held(target: Path, *, fold_wal: bool = False) -> Generator[None]:
    """Hold target's exclusive lock or raise DatabaseInUse, folding the WAL into the file when
    fold_wal is set.
    """
    if not target.is_file():
        yield
        return
    conn = sqlite3.connect(target, isolation_level=None, timeout=0)
    try:
        try:
            conn.execute("PRAGMA locking_mode = EXCLUSIVE")
            conn.execute("BEGIN EXCLUSIVE")
            conn.execute("ROLLBACK")
            if fold_wal:
                conn.execute("PRAGMA journal_mode = DELETE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            raise DatabaseInUse(
                f"another process has {target} open; stop the commands using it, such as"
                " ingest --watch, and try again"
            ) from exc
        except sqlite3.DatabaseError:
            pass
        yield
    finally:
        conn.close()


def _copy(source: Path, partial: Path) -> int:
    reader = db.connect_readonly(source)
    try:
        copy = sqlite3.connect(partial, isolation_level=None)
        try:
            reader.backup(copy)
            problems = [row[0] for row in copy.execute("PRAGMA integrity_check")]
            if problems != ["ok"]:
                raise IntegrityCheckFailed(
                    f"the copy of {source} failed its integrity check: {'; '.join(problems)}"
                )
            copy.execute("PRAGMA journal_mode = DELETE")
            return db.schema_version(copy)
        finally:
            copy.close()
    finally:
        reader.close()


def _link_in(partial: Path, target: Path) -> None:
    _refuse_existing(target, replace=False)
    try:
        os.link(partial, target)
    except FileExistsError as exc:
        raise DatabaseExists(f"{target.parent} already holds {target.name}") from exc


def _swap_in(partial: Path, target: Path) -> None:
    for leftover in target.parent.glob(f".{target.name}.*{REPLACED_SUFFIX}"):
        shutil.rmtree(leftover, ignore_errors=True)
    with _held(target):
        aside = Path(
            tempfile.mkdtemp(prefix=f".{target.name}.", suffix=REPLACED_SUFFIX, dir=target.parent)
        )
        moved: list[Path] = []
        try:
            for path in sidecars(target):
                if path.exists() or path.is_symlink():
                    path.rename(aside / path.name)
                    moved.append(path)
            os.replace(partial, target)
        except BaseException:
            for path in reversed(moved):
                (aside / path.name).rename(path)
            aside.rmdir()
            raise
    shutil.rmtree(aside)
