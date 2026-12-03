from __future__ import annotations

import fcntl
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path

from computer_history.failures import CommandFailed

RUN_LOCK_NAME = ".classify.lock"
RUN_LOCK_WAIT_SECONDS = 60.0
RUN_LOCK_POLL_SECONDS = 1.0


class RunBusy(CommandFailed):
    """Another classification run held the lock for the whole wait."""


@contextmanager
def holding_run_lock(
    db_path: Path,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Generator[None]:
    """Hold the classification run lock beside the database for the block, waiting up to a minute
    for another run to let it go; with no folder for the database there is nothing to guard."""
    if not db_path.parent.is_dir():
        yield
        return
    with (db_path.parent / RUN_LOCK_NAME).open("a") as held:
        deadline = clock() + RUN_LOCK_WAIT_SECONDS
        while True:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                left = deadline - clock()
                if left <= 0:
                    raise RunBusy("a classification run is already going") from None
                sleep(min(RUN_LOCK_POLL_SECONDS, left))
        try:
            yield
        finally:
            fcntl.flock(held, fcntl.LOCK_UN)
