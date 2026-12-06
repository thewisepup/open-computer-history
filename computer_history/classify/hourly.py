from __future__ import annotations

import sqlite3
from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path

from computer_history.classify.api_key import require_api_key
from computer_history.classify.audit import prune_expired_calls
from computer_history.classify.client import ModelClient
from computer_history.classify.needs_you import notify_needs_you
from computer_history.classify.run import RunReport
from computer_history.classify.spend import SpendCap
from computer_history.classify.startup import StartupGate
from computer_history.classify.streak import classify_counted, classify_streak
from computer_history.classify.windows import SourceHealth
from computer_history.host import Host
from computer_history.sources import notify_streak
from computer_history.store import Profile


def hourly_run(
    conn: sqlite3.Connection,
    host: Host,
    client_for: Callable[[str], ModelClient],
    *,
    db_path: Path,
    profile: Profile,
    now: datetime,
    health: SourceHealth,
    horizon: timedelta,
    cap: SpendCap,
    text_budget: int,
) -> RunReport | StartupGate | None:
    """One hourly classification run: the call audit pruned before the profile's API key is
    needed, the run made with the client client_for builds from that key and counted on its
    failure streak, then the needs-you items notified however the run ended. Without a key it
    raises ClassifierOff, counted on nothing and notifying nothing."""
    prune_expired_calls(conn, now)
    client = client_for(require_api_key(host, profile))
    streak = classify_streak(db_path, partial(notify_streak, host))
    try:
        return classify_counted(
            conn,
            client,
            host,
            streak,
            now=now,
            health=health,
            horizon=horizon,
            cap=cap,
            text_budget=text_budget,
        )
    finally:
        notify_needs_you(conn, db_path, profile, host, now=now, horizon=horizon, cap=cap)
