from __future__ import annotations


class CommandFailed(Exception):
    """A command's failure, carrying the message printed after the command's name and the exit
    code it returns.
    """

    exit_code: int = 1

    @property
    def message(self) -> str:
        return str(self)
