from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from computer_history.model_eval.results import newest_results, read_results
from computer_history.model_eval.review.queues import (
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
from computer_history.store import live_folder, refuse_live


@dataclass(frozen=True)
class OpenedReview:
    """The queues ready to review, how many windows were re-shown, and why a queue is missing."""

    sessions: dict[Queue, ReviewSession]
    reshown: int
    missing: dict[Queue, str]


REVIEW_SEED = 0


def open_review(*, results: Path | None, finalists: list[str], now: datetime) -> OpenedReview:
    """Each queue's saved session, or a new one where it can be built, refusing an eval folder
    that resolves into the live folder."""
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
    compare_path = session_path(Queue.COMPARE, results.stem)
    if compare_path.exists():
        sessions[Queue.COMPARE] = read_session(compare_path)
        return OpenedReview(sessions, reshown, missing)
    saved = read_results(results)
    picked = finalists or saved.finalists()
    if not finalists and len(picked) < 2:
        missing[Queue.COMPARE] = f"fewer than two models passed every gate in {results}"
    else:
        sessions[Queue.COMPARE] = _saved(compare_session(saved, picked, seed=REVIEW_SEED))
    return OpenedReview(sessions, reshown, missing)


def _saved(session: ReviewSession) -> ReviewSession:
    write_session(session)
    return session
