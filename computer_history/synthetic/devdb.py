from __future__ import annotations

import json
import os
import shutil
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from computer_history.failures import LIBRARY_FAILURES, named
from computer_history.sources.capture_spool import configured_spool_path
from computer_history.store import (
    LiveDatabaseRefused,
    Profile,
    configured_db_path,
    default_db_path,
    existing_database_files,
    live_folder,
    refuse_live,
    sidecars,
)
from computer_history.synthetic.build import DATABASE_NAME, MANIFEST_NAME, BuildFailed
from computer_history.synthetic.cache import (
    CachedDataset,
    cache_root,
    cached_dataset,
    copy_dataset,
)
from computer_history.synthetic.generate import DatasetInputs

KNOWN_DATABASE_NAMES = (DATABASE_NAME, *(path.name for path in sidecars(Path(DATABASE_NAME))))
KNOWN_NAMES = (MANIFEST_NAME, *KNOWN_DATABASE_NAMES)


class OutputNotAFolder(NotADirectoryError):
    pass


class OutputExists(FileExistsError):
    pass


@dataclass(frozen=True)
class DevDatabase:
    """The dataset copied out, its files, and how many windows its build replayed from a
    recording and how many it had the answer key label."""

    dataset: CachedDataset
    copied: tuple[Path, ...]
    replayed: int
    answered_from_key: int


def _live_folders(explicit_db: str | os.PathLike[str] | None, profile: Profile) -> tuple[Path, ...]:
    default = default_db_path(profile)
    configured = (configured_db_path(None, profile), configured_db_path(explicit_db, profile))
    folders = {live_folder(), default.parent, *(db.parent for db in configured)}
    folders.add(configured_spool_path(None, default))
    return tuple(sorted(folder.expanduser().resolve() for folder in folders))


def make_dev_database(
    inputs: DatasetInputs,
    out: Path,
    *,
    explicit_db: str | os.PathLike[str] | None,
    profile: Profile,
    force: bool = False,
) -> DevDatabase:
    """Build or reuse the cached dataset and copy its files into the out folder, never one of
    the profile's live folders.
    """
    try:
        live = _live_folders(explicit_db, profile)
        target = out.expanduser().resolve()
        refuse_live([target], live)
        if target.exists() and not target.is_dir():
            raise OutputNotAFolder(f"{out} is a file, not a folder")
        _refuse_existing(out, _in_the_way(target, KNOWN_NAMES), force)
        dataset = cached_dataset(inputs, cache_root())
        replayed, answered = replayed_and_answered(dataset.manifest_path)
        names = [*(item.name for item in sorted(dataset.folder.iterdir())), *KNOWN_NAMES]
        refuse_live([target / name for name in names], live, replaced=True)
        in_the_way = _in_the_way(target, names)
        _refuse_existing(out, in_the_way, force)
        for path in in_the_way:
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()
        return DevDatabase(dataset, copy_dataset(dataset, target), replayed, answered)
    except (LiveDatabaseRefused, OutputExists, OutputNotAFolder, BuildFailed):
        raise
    except LIBRARY_FAILURES as exc:
        raise BuildFailed(named(exc)) from exc


def replayed_and_answered(manifest: Path) -> tuple[int, int]:
    """How many windows the dataset's build replayed from a recording and how many it had the
    answer key label, as its manifest says."""
    found: object = json.loads(manifest.read_text(encoding="utf-8"))
    try:
        classification = cast(Mapping[str, Mapping[str, int]], found)["classification"]
        return int(classification["replayed"]), int(classification["answered_from_key"])
    except (KeyError, TypeError):
        raise BuildFailed(
            f"{manifest} was written before datasets were classified; delete the dataset cache"
            " to rebuild it"
        ) from None


def _refuse_existing(out: Path, in_the_way: Sequence[Path], force: bool) -> None:
    if in_the_way and not force:
        names = ", ".join(path.name for path in in_the_way)
        raise OutputExists(f"{out} already holds {names}; pass --force to replace them")


def _in_the_way(target: Path, names: Iterable[str]) -> list[Path]:
    found = {target / name for name in names if name not in KNOWN_DATABASE_NAMES}
    others = {path for path in found if path.exists() or path.is_symlink()}
    return sorted(others.union(existing_database_files(target / DATABASE_NAME)))
