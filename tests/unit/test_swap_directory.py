from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from computer_history.store import swap_directory

Tree = tuple[str, object] | None
MAX_STEP = 6


class _Killed(BaseException):
    pass


def snapshot(path: Path) -> Tree:
    if path.is_symlink():
        return ("link", os.readlink(path))
    if path.is_file():
        return ("file", path.read_bytes())
    if path.is_dir():
        return ("dir", tuple((child.name, snapshot(child)) for child in sorted(path.iterdir())))
    return None


def make_tree(path: Path, label: str) -> None:
    (path / "Contents" / "MacOS").mkdir(parents=True)
    (path / "Contents" / "Info.plist").write_text(f"{label} plist")
    (path / "Contents" / "MacOS" / "agent").write_bytes(label.encode() * 3)


def place(path: Path, kind: str, label: str) -> None:
    if kind == "directory":
        make_tree(path, label)
    elif kind == "file":
        path.write_text(f"{label} file")
    elif kind == "symlink":
        path.symlink_to(f"elsewhere-{label}")


@contextmanager
def faults(kind: str, step: int) -> Iterator[None]:
    """Count the filesystem calls swap_directory makes, failing or dying from the given one."""
    count = [0]
    failed = [False]

    def counted(real: Callable[..., object]) -> Callable[..., object]:
        def call(*args: object, **kwargs: object) -> object:
            current = count[0]
            count[0] += 1
            if kind == "crash" and current >= step:
                raise _Killed
            if kind == "fail" and current == step and not failed[0]:
                failed[0] = True
                raise OSError("injected")
            return real(*args, **kwargs)

        return call

    patch = pytest.MonkeyPatch()
    patch.setattr(Path, "rename", counted(Path.rename))
    patch.setattr(Path, "unlink", counted(Path.unlink))
    patch.setattr(os, "replace", counted(os.replace))
    patch.setattr(shutil, "rmtree", counted(shutil.rmtree))
    try:
        yield
    finally:
        patch.undo()


@given(
    target_kind=st.sampled_from(["missing", "directory", "file", "symlink"]),
    keep_kind=st.sampled_from(["none", "missing", "occupied"]),
    leftover=st.booleans(),
    fault=st.sampled_from(["fail", "crash"]),
    step=st.integers(0, MAX_STEP),
)
def test_a_failed_or_killed_swap_leaves_a_whole_tree_and_the_next_one_repairs_it(
    target_kind: str, keep_kind: str, leftover: bool, fault: str, step: int
) -> None:
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        target, aside = root / "Agent.app", root / ".Agent.app.old"
        keep = None if keep_kind == "none" else root / "Agent.fell-back.app"
        place(target, target_kind, "old")
        if leftover:
            make_tree(aside, "leftover")
        if keep is not None and keep_kind == "occupied":
            make_tree(keep, "kept")
        staged, fresh = root / ".Agent.app.staged", root / ".Agent.app.fresh"
        make_tree(staged, "new")
        make_tree(fresh, "fresh")
        before = snapshot(target)
        old = before if target_kind != "missing" else snapshot(aside)
        new, newest = snapshot(staged), snapshot(fresh)
        earlier = {snapshot(keep) if keep is not None else None, old}

        raised = None
        with faults(fault, step):
            try:
                swap_directory(staged, target, keep=keep)
            except (OSError, _Killed) as exc:
                raised = exc

        if fault == "fail":
            assert snapshot(target) in ({before, old} if raised else {new})
        else:
            assert snapshot(target) in (old, new) or snapshot(aside) == old

        swap_directory(fresh, target, keep=keep)

        assert snapshot(target) == newest
        assert not os.path.lexists(aside)
        assert not os.path.lexists(fresh)
        if keep is not None:
            assert snapshot(keep) in earlier | {new}
            assert snapshot(keep) is not None or keep_kind == "missing"


def test_a_swap_with_nothing_in_the_way_renames_the_staged_tree_in(tmp_path: Path) -> None:
    staged, target = tmp_path / "staged", tmp_path / "target"
    make_tree(staged, "new")
    expected = snapshot(staged)

    swap_directory(staged, target)

    assert snapshot(target) == expected
    assert sorted(path.name for path in tmp_path.iterdir()) == ["target"]


def test_a_swap_with_keep_moves_the_old_tree_there(tmp_path: Path) -> None:
    staged, target, keep = tmp_path / "staged", tmp_path / "target", tmp_path / "kept"
    make_tree(staged, "new")
    make_tree(target, "old")
    make_tree(keep, "older")
    old, new = snapshot(target), snapshot(staged)

    swap_directory(staged, target, keep=keep)

    assert (snapshot(target), snapshot(keep)) == (new, old)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["kept", "target"]
