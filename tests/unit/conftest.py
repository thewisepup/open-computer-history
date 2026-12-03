"""A temp home with its own live and dev folders, a checkout to run code from, and a CLI runner."""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path

import pytest
from cli_output import PinNow, RunCli
from fake_model import NoLiveModel

from computer_history import cli
from computer_history.cli import dev as cli_dev
from computer_history.cli import dev_eval as cli_dev_eval
from computer_history.cli import formatting as cli_formatting
from computer_history.host import Host
from computer_history.store import Profile, data_folder, live_folder


@pytest.fixture(autouse=True)
def no_live_eval_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_dev_eval, "OpenRouterClient", NoLiveModel)
    monkeypatch.setattr(cli_dev, "OpenRouterClient", NoLiveModel)


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    folder = tmp_path / "home"
    monkeypatch.setenv("HOME", str(folder))
    return folder


@pytest.fixture
def live(home: Path) -> Path:
    folder = live_folder()
    folder.mkdir(parents=True)
    return folder


@pytest.fixture
def dev(home: Path) -> Path:
    return data_folder(Profile.DEV)


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    code = tmp_path / "checkout" / "computer_history"
    code.mkdir(parents=True)
    return code


@pytest.fixture
def run(capsys: pytest.CaptureFixture[str]) -> RunCli:
    def run_cli(code: Path, *argv: str, host: Host | None = None) -> tuple[int, list[str], str]:
        exit_code = cli.main(list(argv), code=code, host=host)
        captured = capsys.readouterr()
        return exit_code, captured.out.splitlines(), captured.err

    return run_cli


@pytest.fixture
def pin_now(monkeypatch: pytest.MonkeyPatch) -> PinNow:
    """Pin the clock every CLI command reads to the given instant, and return that instant."""

    def pin(at: datetime) -> datetime:
        monkeypatch.setattr(cli_formatting, "utc_now", lambda: at)
        return at

    return pin


@pytest.fixture
def local_zone() -> Iterator[Callable[[str], None]]:
    """Set the local time zone by name for the test, and put the previous one back after."""
    saved = os.environ.get("TZ")

    def use(name: str) -> None:
        os.environ["TZ"] = name
        time.tzset()

    yield use
    if saved is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = saved
    time.tzset()
