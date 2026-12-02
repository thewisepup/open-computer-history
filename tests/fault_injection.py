from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from typing import Literal

import pytest

Fault = Literal["fail", "crash"]


class Killed(BaseException):
    """What a killed process looks like: nothing after it runs, rollbacks included."""


@contextmanager
def faults(calls: Sequence[tuple[object, str]], fault: Fault, step: int) -> Iterator[None]:
    """Count the given calls, failing the one at step once or killing every one from it on."""
    count = [0]

    def counted(real: Callable[..., object]) -> Callable[..., object]:
        def call(*args: object, **kwargs: object) -> object:
            current = count[0]
            count[0] += 1
            if fault == "crash" and current >= step:
                raise Killed
            if fault == "fail" and current == step:
                raise OSError("injected")
            return real(*args, **kwargs)

        return call

    with pytest.MonkeyPatch.context() as patch:
        for owner, name in calls:
            patch.setattr(owner, name, counted(getattr(owner, name)))
        yield
