import os
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

from computer_history.host import GIT_LOCATION_VARS

ROOT_CONFTEST = Path(__file__).resolve().parent.parent / "conftest.py"


def root_conftest(config: pytest.Config) -> ModuleType:
    for plugin in config.pluginmanager.get_plugins():
        if isinstance(plugin, ModuleType) and plugin.__file__ == str(ROOT_CONFTEST):
            return plugin
    raise AssertionError(f"{ROOT_CONFTEST} is not loaded as a plugin")


def test_auto_workers_are_capped_off_ci(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> None:
    hook = root_conftest(request.config).pytest_xdist_auto_num_workers
    monkeypatch.delenv("CI", raising=False)
    assert hook(request.config) == 4
    monkeypatch.setenv("CI", "true")
    assert hook(request.config) is None


def test_git_location_vars_are_absent() -> None:
    assert GIT_LOCATION_VARS.isdisjoint(os.environ)


def test_git_location_vars_set_before_the_run_are_cleared(tmp_path: Path) -> None:
    env = {**os.environ, **{name: str(tmp_path / name) for name in GIT_LOCATION_VARS}}
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            f"{__file__}::test_git_location_vars_are_absent",
        ],
        cwd=ROOT_CONFTEST.parent.parent,
        env=env,
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stdout + run.stderr
