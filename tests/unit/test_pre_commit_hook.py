from __future__ import annotations

import subprocess
from pathlib import Path

HOOK = Path(__file__).resolve().parents[2] / ".githooks" / "pre-commit"


def test_an_absolute_hooks_path_is_refused(tmp_path: Path) -> None:
    absolute = str(HOOK.parent)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "config", "core.hooksPath", absolute], check=True)

    result = subprocess.run(["sh", str(HOOK)], cwd=tmp_path, capture_output=True, text=True)

    assert result.returncode == 1
    assert result.stderr == (
        f"pre-commit: core.hooksPath is absolute ({absolute}); "
        "run: git config core.hooksPath .githooks\n"
    )
