from __future__ import annotations

import pytest


def logged(caplog: pytest.LogCaptureFixture, message: str) -> list[dict[str, object]]:
    return [vars(r) for r in caplog.records if r.getMessage() == message]
