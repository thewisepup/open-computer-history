"""The review queues behind the labelling page: real windows to label, synthetic windows to
audit and finalists to compare, each saved after every key so a sitting resumes where it
stopped.

opening.py  open_review: refuse a folder inside the live one, then each queue's session read
  |         back or built (audit from the synthetic windows, compare from the newest results
  |         file's finalists), with labelled windows a day old mixed back into the label queue
  +-- session.py  a queue's saved session: its windows, the items shown (each with its
  |               suggested label, whether it was planted wrong, which item it repeats,
  |               the finalists' answers), the order, the answers and the undo history;
  |               the real labelled-window file rewritten from accepted labels
  +-- queues.py   building the label queue from drawn windows and their pre-labels (about
  |               one in twenty planted wrong), the audit and compare queues, and up to ten
  |               re-shown windows spread over what is left
  +-- actions.py  one key's change to a session (accept, accept a run of alike windows,
  |               step or set a field, take the previous window's value, mark, flag, note,
  |               undo, go to a window)
  +-- report.py   progress and the time left, each sitting's planted checks caught,
                  re-shown windows' agreement, audit marks and finalist picks
"""

from computer_history.model_eval.review.actions import (
    Action,
    Field,
    Key,
    KeyRefused,
    Moment,
    apply_key,
    field_values,
    run_of_alike,
)
from computer_history.model_eval.review.opening import open_review
from computer_history.model_eval.review.queues import (
    PLANTED_SHARE,
    RESHOWN_WINDOWS,
    add_reshows,
    label_session,
)
from computer_history.model_eval.review.report import (
    MAX_MISSED_PLANTS,
    MAX_RESHOW_DISAGREEMENT,
    ReviewReport,
    review_report,
)
from computer_history.model_eval.review.session import (
    AuditMark,
    Queue,
    ReviewSession,
    SessionChanged,
    read_session,
    real_windows_path,
    session_path,
    write_real_windows,
    write_session,
)

__all__ = [
    "MAX_MISSED_PLANTS",
    "MAX_RESHOW_DISAGREEMENT",
    "PLANTED_SHARE",
    "RESHOWN_WINDOWS",
    "Action",
    "AuditMark",
    "Field",
    "Key",
    "KeyRefused",
    "Moment",
    "Queue",
    "ReviewReport",
    "ReviewSession",
    "SessionChanged",
    "add_reshows",
    "apply_key",
    "field_values",
    "label_session",
    "open_review",
    "read_session",
    "real_windows_path",
    "review_report",
    "run_of_alike",
    "session_path",
    "write_real_windows",
    "write_session",
]
