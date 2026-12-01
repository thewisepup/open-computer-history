"""The verification driver, chv, run as a subprocess with its state and evidence in a temp dir."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

REPO = Path(__file__).resolve().parent.parent
CHV = REPO / ".claude" / "skills" / "verify-computer-history" / "scripts" / "chv"
CLI = Path(sys.executable).parent / "computer-history"


def needs_tools() -> None:
    """Skip without the CLI beside this Python or the sqlite3 shell; fail instead on CI."""
    missing = [str(CLI)] if not CLI.exists() else []
    missing += [tool for tool in ("sqlite3", "curl", "git") if shutil.which(tool) is None]
    if missing and os.environ.get("CI"):
        pytest.fail(f"chv needs {', '.join(missing)} on CI")
    if missing:
        pytest.skip(f"chv needs {', '.join(missing)}")


@dataclass
class Chv:
    """chv with its state root, evidence root, Python and CLI set, and the run it started."""

    root: Path
    run_id: str | None = None
    aw_pid: int | None = None

    @property
    def state(self) -> Path:
        return self.root / "state" / "chv"

    @property
    def evidence(self) -> Path:
        return self.root / "evidence"

    def env(self) -> dict[str, str]:
        env = {name: value for name, value in os.environ.items() if name != "CHV_RUN"}
        env.update(
            CHV_STATE_ROOT=str(self.root / "state"),
            CHV_EVIDENCE_ROOT=str(self.evidence),
            CHV_PYTHON=sys.executable,
            CHV_CLI=str(CLI),
        )
        if self.run_id is not None:
            env["CHV_RUN"] = self.run_id
        return env

    def __call__(self, *args: str, timeout: float = 120) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(CHV), *args],
            env=self.env(),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )

    def json(self, *args: str) -> Any:
        done = self(*args)
        assert done.returncode == 0, f"exit {done.returncode}\n{done.stdout}\n{done.stderr}"
        return json.loads(done.stdout)

    @contextlib.contextmanager
    def up(self, *args: str) -> Iterator[Chv]:
        """Start a run, and always tear it down, killing its fake ActivityWatch if down cannot."""
        done = self("up", *args)
        assert done.returncode == 0, f"exit {done.returncode}\n{done.stdout}\n{done.stderr}"
        exported = done.stdout.strip()
        assert exported.startswith("export CHV_RUN="), done.stdout
        self.run_id = exported.removeprefix("export CHV_RUN=")
        self.aw_pid = pid = int((self.state / self.run_id / "aw.pid").read_text())
        try:
            yield self
        finally:
            down = self("down")
            if alive(pid):
                os.kill(pid, signal.SIGKILL)
            assert down.returncode == 0, down.stderr


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True
