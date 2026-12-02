from __future__ import annotations

from pathlib import Path
from types import ModuleType

import pytest
from cli_output import RunCli
from fake_host import FakeHost

from computer_history.cli import backup as cli_backup
from computer_history.cli import install as cli_install
from computer_history.cli import update as cli_update
from computer_history.stable import (
    BackupFailed,
    InstallFailed,
    RestoreFailed,
    RollbackFailed,
    UpdateFailed,
)

REASON = "the reason (nothing was changed)"
DOMAIN_FAILURES = [
    (("backup",), cli_backup, "take_daily_backup", BackupFailed),
    (("restore", "2026-01-02"), cli_backup, "restore_backup", RestoreFailed),
    (("install",), cli_install, "install", InstallFailed),
    (("uninstall",), cli_install, "uninstall", InstallFailed),
    (("update",), cli_update, "update", UpdateFailed),
    (("rollback",), cli_update, "rollback", RollbackFailed),
]


@pytest.mark.parametrize(
    ("argv", "module", "name", "error"),
    DOMAIN_FAILURES,
    ids=[argv[0] for argv, *_ in DOMAIN_FAILURES],
)
def test_a_domain_failure_prints_the_command_and_its_message_and_exits_1(
    run: RunCli,
    home: Path,
    checkout: Path,
    monkeypatch: pytest.MonkeyPatch,
    argv: tuple[str, ...],
    module: ModuleType,
    name: str,
    error: type[Exception],
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise error(REASON)

    monkeypatch.setattr(module, name, fail)

    code, _, err = run(checkout, *argv, host=FakeHost())

    assert (code, err) == (1, f"{argv[0]} failed: {REASON}\n")
