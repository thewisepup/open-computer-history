from __future__ import annotations

import sqlite3

from computer_history.failures import CommandFailed
from computer_history.sources import projection_state


class SignalsOutdated(CommandFailed):
    """Stored signals were projected before this code's projection version, so they may still
    hold secrets."""


def require_current_signals(conn: sqlite3.Connection) -> None:
    """Raise SignalsOutdated while the signals were projected by an older projection version."""
    projection = projection_state(conn)
    if not projection.current:
        raise SignalsOutdated(
            f"signals were projected with projection v{projection.stored}, before this code's"
            f" v{projection.code}, and may still hold secrets; run `computer-history"
            " rebuild-signals` first"
        )
