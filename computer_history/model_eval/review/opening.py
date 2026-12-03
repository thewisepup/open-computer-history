from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from computer_history.failures import CommandFailed
from computer_history.model_eval.results import newest_results, read_results
from computer_history.model_eval.review.queues import (
    CompareRefused,
    add_reshows,
    audit_session,
    compare_session,
)
from computer_history.model_eval.review.session import (
    Queue,
    ReviewSession,
    read_session,
    session_path,
    write_session,
)
from computer_history.model_eval.window_files import (
    eval_folder,
    read_window_file,
    synthetic_windows_path,
)
from computer_history.store import Profile, live_folder, refuse_live

REVIEW_SEED = 0


class ReviewRefused(CommandFailed):
    """The review page asked of the stable install, which never serves it."""


@dataclass(frozen=True)
class OpenedReview:
    """The queues ready to review, how many windows were re-shown, and why a queue is missing."""

    sessions: Mapping[Queue, ReviewSession]
    reshown: int
    missing: Mapping[Queue, str]


def open_review(
    *, profile: Profile, results: Path | None, finalists: list[str], now: datetime
) -> OpenedReview:
    """Each queue's saved session, or a new one where it can be built from dev's eval folder."""
    if profile is not Profile.DEV:
        raise ReviewRefused("the review page serves only dev's eval folder; run it from a checkout")
    refuse_live([eval_folder().resolve()], [live_folder().resolve()])
    sessions: dict[Queue, ReviewSession] = {}
    missing: dict[Queue, str] = {}
    reshown = 0
    label_path = session_path(Queue.LABEL)
    if label_path.exists():
        label = read_session(label_path)
        reshown = add_reshows(label, now=now, seed=REVIEW_SEED)
        if reshown:
            write_session(label)
        sessions[Queue.LABEL] = label
    else:
        missing[Queue.LABEL] = "no real windows drawn yet: run computer-history dev eval draw"
    audit_path = session_path(Queue.AUDIT)
    if audit_path.exists():
        sessions[Queue.AUDIT] = read_session(audit_path)
    else:
        sessions[Queue.AUDIT] = _saved(audit_session(read_window_file(synthetic_windows_path())))
    results = results or newest_results()
    if results is None:
        missing[Queue.COMPARE] = "no eval run yet: run computer-history dev eval run"
        return OpenedReview(sessions, reshown, missing)
    try:
        sessions[Queue.COMPARE] = _compare(results, finalists)
    except CommandFailed as failed:
        missing[Queue.COMPARE] = failed.message
    return OpenedReview(sessions, reshown, missing)


def _compare(results: Path, finalists: list[str]) -> ReviewSession:
    compare_path = session_path(Queue.COMPARE, results.stem)
    if compare_path.exists():
        return read_session(compare_path)
    saved = read_results(results)
    picked = finalists or saved.finalists()
    if not finalists and len(picked) < 2:
        raise CompareRefused(f"fewer than two models passed every gate in {results}")
    return _saved(compare_session(saved, picked, seed=REVIEW_SEED))


def _saved(session: ReviewSession) -> ReviewSession:
    write_session(session)
    return session
