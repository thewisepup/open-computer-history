from __future__ import annotations

import sqlite3

LIBRARY_FAILURES = (OSError, ValueError, LookupError, sqlite3.Error, RuntimeError)


class CommandFailed(Exception):
    """A command's failure, carrying the message printed after the command's name and the exit
    code it returns.
    """

    exit_code: int = 1

    @property
    def message(self) -> str:
        return str(self)


def named(exc: BaseException) -> str:
    return f"{type(exc).__name__}: {exc}"
