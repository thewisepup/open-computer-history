from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from enum import Enum
from typing import Unpack

from computer_history.logs.fields import Fields, fields

PROGRESS_RECORDS = 5


class Outcome(Enum):
    OK = "ok"
    FAILED = "failed"  # a handled error stopped it
    ABORTED = "aborted"  # it refused to finish and rolled back
    INTERRUPTED = "interrupted"  # Ctrl-C or SIGINT
    CRASHED = "crashed"  # an unexpected exception ended it


def progress_step(total: int, *, at_least: int = 1) -> int:
    return max(at_least, math.ceil(total / PROGRESS_RECORDS))


class Run:
    """The fields a unit of work's summary record carries besides its outcome and duration."""

    def __init__(self) -> None:
        self.record: Fields = {}

    def add(self, **values: Unpack[Fields]) -> None:
        self.record.update(values)


@contextmanager
def unit(
    log: logging.Logger,
    message: str,
    *,
    failed: tuple[type[Exception], ...] = (),
    expected: tuple[type[Exception], ...] = (),
    monotonic: Callable[[], float] = time.monotonic,
) -> Generator[Run]:
    """Write one summary record when the block ends: INFO if it finished, ERROR if not."""
    run = Run()
    began = monotonic()
    outcome, error = Outcome.CRASHED, None
    try:
        yield run
        outcome = Outcome.OK
    except expected:
        outcome = Outcome.ABORTED
        raise
    except failed as exc:
        outcome, error = Outcome.FAILED, exc
        raise
    except KeyboardInterrupt:
        outcome = Outcome.INTERRUPTED
        raise
    finally:
        record: Fields = {
            "outcome": outcome,
            "duration_ms": round((monotonic() - began) * 1000),
            **run.record,
        }
        if outcome is Outcome.OK:
            log.info(message, extra=fields(**record))
        else:
            log.error(message, extra=fields(**record), exc_info=error)
