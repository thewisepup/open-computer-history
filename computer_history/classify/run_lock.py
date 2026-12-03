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


BACKFILL_MARK = "classify-backfill"


class RunBusy(CommandFailed):
    """Another classification run held the lock for the whole wait."""


class BackfillRunning(RunBusy):
    """A classify-backfill run holds the lock, which the hourly run does not wait for."""


@contextmanager
def holding_run_lock(
    db_path: Path,
    *,
    backfill: bool = False,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> Generator[None]:
    """Hold the classification run lock beside the database for the block, marked as a
    backfill's when it is one, waiting up to a minute for another run to let it go, but not for a
    backfill unless this is one too; with no folder for the database there is nothing to guard."""
    if not db_path.parent.is_dir():
        yield
        return
    path = db_path.parent / RUN_LOCK_NAME
    with path.open("a") as held:
        deadline = clock() + RUN_LOCK_WAIT_SECONDS
        while True:
            try:
                fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not backfill and path.read_text() == BACKFILL_MARK:
                    raise BackfillRunning("a classify-backfill run holds the run lock") from None
                left = deadline - clock()
                if left <= 0:
                    raise RunBusy("a classification run is already going") from None
                sleep(min(RUN_LOCK_POLL_SECONDS, left))
        held.truncate(0)
        held.write(BACKFILL_MARK if backfill else "")
        held.flush()
        try:
            yield
        finally:
            held.truncate(0)
            held.flush()
            fcntl.flock(held, fcntl.LOCK_UN)
