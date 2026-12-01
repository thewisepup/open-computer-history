"""scripts/preflight: how each environment check judges what it read."""

from __future__ import annotations

import sys
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[2]


def load_preflight() -> Any:
    loader = SourceFileLoader("preflight", str(REPO / "scripts" / "preflight"))
    spec = spec_from_loader("preflight", loader)
    assert spec is not None
    module = module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses resolve annotations through it
    loader.exec_module(module)
    return module


preflight = load_preflight()


@pytest.mark.parametrize(
    ("value", "status"),
    [
        (".githooks", "ok"),
        ("./.githooks/", "ok"),
        ("/Users/someone/other-checkout/.githooks", "FAIL"),
        ("", "FAIL"),
    ],
)
def test_hooks_path_must_be_the_relative_githooks(value: str, status: str) -> None:
    assert preflight.judge_hooks_path(value).status == status


@pytest.mark.parametrize(("value", "status"), [("false", "ok"), ("", "ok"), ("true", "FAIL")])
def test_bare_repository_fails(value: str, status: str) -> None:
    assert preflight.judge_bare(value).status == status


def test_main_checkout_fails_and_linked_worktree_passes() -> None:
    assert preflight.judge_worktree("/r/.git", "/r/.git").status == "FAIL"
    assert preflight.judge_worktree("/r/.git/worktrees/a", "/r/.git").status == "ok"


def test_missing_venv_points_at_venv_python_without_probing(tmp_path: Path) -> None:
    [check] = preflight.judge_venv(tmp_path, False, None, False)
    assert (check.status, check.fix) == ("FAIL", "scripts/venv-python")


@pytest.mark.parametrize(
    ("origin", "status"),
    [
        ("{root}/computer_history/__init__.py", "ok"),
        ("/elsewhere/main-checkout/computer_history/__init__.py", "FAIL"),
        (None, "FAIL"),
    ],
)
def test_package_must_import_from_this_checkout(
    tmp_path: Path, origin: str | None, status: str
) -> None:
    resolved = origin and origin.format(root=tmp_path)
    package, _ = preflight.judge_venv(tmp_path, True, resolved, False)
    assert package.status == status


def test_setproctitle_in_the_venv_fails(tmp_path: Path) -> None:
    origin = str(tmp_path / "computer_history" / "__init__.py")
    _, clean = preflight.judge_venv(tmp_path, True, origin, False)
    _, tainted = preflight.judge_venv(tmp_path, True, origin, True)
    assert (clean.status, tainted.status) == ("ok", "FAIL")


def test_missing_tools_fail_with_one_brew_command() -> None:
    assert preflight.judge_tools([]).status == "ok"
    check = preflight.judge_tools(["gitleaks", "uv"])
    assert (check.status, check.fix) == ("FAIL", "brew install gitleaks uv")


@pytest.mark.parametrize(("count", "status"), [(0, "ok"), (3, "warn"), (None, "warn")])
def test_being_behind_origin_main_only_warns(count: int | None, status: str) -> None:
    check = preflight.judge_behind(count)
    assert check.status == status
    if count:
        assert str(count) in check.message


def test_a_failure_prints_its_fix_on_the_same_line() -> None:
    line = preflight.judge_bare("true").line()
    assert "\n" not in line
    assert line.startswith("FAIL") and line.endswith("fix: git config core.bare false")
