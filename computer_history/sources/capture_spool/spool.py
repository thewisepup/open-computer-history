from __future__ import annotations

import os
from pathlib import Path

from computer_history.sources.contract import SourceUnavailable

OPEN_FILE = "open.part"
FINISHED_SUFFIX = ".jsonl"
FINISHED_NAME_FORMAT = "%Y%m%dT%H%M%S.%fZ"
UNREADABLE_FOLDER = "unreadable"


class SpoolError(SourceUnavailable):
    """The spool folder could not be listed or changed."""


def finished_files(folder: Path) -> list[Path]:
    """The spool's finished files, oldest first by name, or none if the folder does not exist."""
    try:
        with os.scandir(folder) as entries:
            names = sorted(
                entry.name
                for entry in entries
                if entry.name.endswith(FINISHED_SUFFIX)
                and not entry.name.startswith(".")
                and entry.is_file(follow_symlinks=False)
            )
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise SpoolError(f"cannot list the spool at {folder}: {exc}") from exc
    return [folder / name for name in names]


FileIdentity = tuple[int, int, int, int]


def read_lines(path: Path) -> list[bytes]:
    """The file's lines without their line endings."""
    return read_file(path)[0]


def read_file(path: Path) -> tuple[list[bytes], FileIdentity]:
    """The file's lines without line endings, and what tells it from a later file of that name."""
    with path.open("rb") as handle:
        info = os.fstat(handle.fileno())
        lines = handle.read().split(b"\n")
    if lines and not lines[-1]:
        lines.pop()
    return lines, _identity(info)


def _identity(info: os.stat_result) -> FileIdentity:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def remove_finished(path: Path, identity: FileIdentity) -> None:
    """Delete a stored finished file, unless a later file has taken its name."""
    try:
        if _identity(path.lstat()) == identity:
            path.unlink(missing_ok=True)
    except FileNotFoundError:
        return
    except OSError as exc:
        raise SpoolError(f"cannot remove stored spool file {path}: {exc}") from exc


def set_aside(path: Path, identity: FileIdentity | None = None) -> Path | None:
    """Move a file into the spool's unreadable folder under a name no other file there has.

    Returns where it went, or None if the file, or the one with that identity, is gone.
    """
    folder = path.parent / UNREADABLE_FOLDER
    target = folder / path.name
    copy = 0
    try:
        folder.mkdir(exist_ok=True)
        while True:
            try:
                os.link(path, target)
                break
            except FileExistsError:
                copy += 1
                target = folder / f"{path.stem}.{copy}{path.suffix}"
        if identity is not None and _identity(target.lstat()) != identity:
            target.unlink()
            return None
        path.unlink(missing_ok=True)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise SpoolError(f"cannot move spool file {path} aside: {exc}") from exc
    return target
