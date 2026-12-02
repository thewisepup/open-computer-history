"""scripts/check-changed: which unit tests a diff's changed files reach."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]
EVERYTHING = "everything"

TREE = {
    "computer_history/__init__.py": "",
    "computer_history/store/__init__.py": (
        "from computer_history.store.db import connect\n"
        "from computer_history.store.paths import DB_ENV\n"
    ),
    "computer_history/store/db.py": "def connect(): ...\n",
    "computer_history/store/paths.py": "DB_ENV = 'DB'\n",
    "computer_history/status.py": "from computer_history.store import connect\n",
    "computer_history/cli/__init__.py": "from .app import main\n",
    "computer_history/cli/app.py": "from computer_history import status\ndef main(): ...\n",
    "tests/conftest.py": (
        "import pytest\n"
        "from fake_clock import Clock\n"
        "from computer_history.store import DB_ENV, connect\n\n"
        "@pytest.fixture(autouse=True)\n"
        "def no_db_env(monkeypatch):\n"
        "    monkeypatch.delenv(DB_ENV, raising=False)\n\n"
        "@pytest.fixture\n"
        "def conn():\n"
        "    return connect()\n\n"
        "@pytest.fixture\n"
        "def clock():\n"
        "    return Clock()\n"
    ),
    "tests/fake_clock.py": "",
    "tests/fake_spool.py": "from computer_history.cli import app\n",
    "tests/unit/test_status.py": "from computer_history.status import connect\n",
    "tests/unit/test_cli.py": "from computer_history.cli import main\n",
    "tests/unit/test_spool.py": "from fake_spool import app\n",
    "tests/unit/test_store.py": "def test_opens(conn): ...\n",
    "tests/unit/test_clock.py": "def test_ticks(clock): ...\n",
    "tests/unit/test_docs.py": "DOC = 'docs/spec.md'\n",
    "tests/unit/test_hook.py": "HOOK = 'guard.py'\n",
    "tests/data/test_dataset.py": "",
}


def load_script() -> ModuleType:
    path = REPO / "scripts" / "check-changed"
    loader = importlib.machinery.SourceFileLoader("check_changed", str(path))
    spec = importlib.util.spec_from_loader("check_changed", loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_changed"] = module
    loader.exec_module(module)
    return module


check_changed = load_script()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    for path, text in TREE.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    return tmp_path


def selected(repo: Path, *changed: str) -> set[str] | str:
    plan = check_changed.select(list(changed), repo, lambda path: path.endswith(".md"))
    if plan.everything:
        return EVERYTHING
    return {path.removeprefix("tests/unit/") for path in plan.tests}


@pytest.mark.parametrize(
    ("changed", "tests"),
    [
        (("tests/unit/test_status.py",), {"test_status.py"}),
        (
            ("computer_history/store/db.py",),
            {"test_status.py", "test_cli.py", "test_spool.py", "test_store.py"},
        ),
        (("computer_history/status.py",), {"test_status.py", "test_cli.py", "test_spool.py"}),
        (("computer_history/cli/app.py",), {"test_cli.py", "test_spool.py"}),
        (("tests/fake_spool.py",), {"test_spool.py"}),
        (("tests/fake_clock.py",), {"test_clock.py"}),
        (("docs/spec.md",), {"test_docs.py"}),
        (("docs/plan.md", "notes/todo.md"), set()),
        (("tests/data/test_dataset.py",), set()),
    ],
)
def test_a_change_runs_the_unit_tests_that_import_or_name_it(
    repo: Path, changed: tuple[str, ...], tests: set[str]
) -> None:
    assert selected(repo, *changed) == tests


def test_a_name_a_package_reexports_ties_its_importers_to_the_defining_module_only(
    repo: Path,
) -> None:
    (repo / "tests/conftest.py").write_text("", encoding="utf-8")

    assert selected(repo, "computer_history/store/paths.py") == set()
    assert selected(repo, "computer_history/store/__init__.py") == {
        "test_status.py",
        "test_cli.py",
        "test_spool.py",
    }


@pytest.mark.parametrize(
    "changed",
    [
        "tests/conftest.py",
        "tests/unit/conftest.py",
        "pyproject.toml",
        "computer_history/store/paths.py",
        "computer_history/store/migrations/001_init.sql",
        "computer_history/gone.py",
        ".github/workflows/fix-conflicts.yml",
        ".claude/settings.json",
        ".claude/hooks/guard.py",
    ],
)
def test_a_change_every_test_runs_or_nothing_maps_runs_all_of_tests_unit(
    repo: Path, changed: str
) -> None:
    assert selected(repo, changed) == EVERYTHING


def test_each_selected_test_says_which_import_chain_reached_it(repo: Path) -> None:
    plan = check_changed.select(["computer_history/store/db.py"], repo)

    assert plan.tests["tests/unit/test_cli.py"] == (
        "imports computer_history/cli/app.py -> computer_history/status.py"
        " -> computer_history/store/db.py"
    )
    assert plan.tests["tests/unit/test_store.py"] == "fixture conn -> computer_history/store/db.py"
