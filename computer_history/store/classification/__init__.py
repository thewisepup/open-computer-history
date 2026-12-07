"""The classification side of the store: what classify decides and what it may choose from.

projects.py, work_types.py -> the projects and work types a window may be labelled with;
                              a name resolved to its project through merges, the model's
                              proposed projects; add_work_types, the user's new work types
                              checked against the stored ones and inserted, one transaction
ledger.py                  -> the classified frontier (one row per decided classification
                              window, its window label and missing streams, late_windows:
                              those late data has reached) and classification_runs
                              (classification and work-type suggestion runs), written and
                              read back, with what runs spent per window and per token;
                              grid_floor, the window an instant falls in
calls.py                   -> the call audit: each model call's prompt, reply, errors and
                              cost, pruned by age
blocks.py                  -> record_windows: ledger rows (replacing those taken again for
                              late data) + blocks rebuilt from window labels around locked
                              time, one transaction; record_correction: a corrected block +
                              the blocks it lands on rebuilt, one transaction; blocks_between
                              for the timeline
bootstrap.py               -> the bootstrap re-label: queued once, started over the labelled
                              windows decided until then, and how far it is done;
                              relabel_windows, the labelled windows a re-label takes, outside
                              corrected blocks
"""

from computer_history.store.classification.blocks import (
    MAX_BLOCK_TAGS,
    StoredBlock,
    blocks_between,
    record_correction,
    record_windows,
)
from computer_history.store.classification.bootstrap import (
    BootstrapRelabel,
    bootstrap_done_from,
    bootstrap_relabel,
    queue_bootstrap,
    relabel_extent,
    relabel_windows,
    start_bootstrap,
)
from computer_history.store.classification.calls import (
    CallCounts,
    ClassificationCall,
    StoredCall,
    insert_call,
    prune_calls,
    run_call_counts,
    window_calls,
)
from computer_history.store.classification.ledger import (
    CLASSIFICATION_WINDOW,
    MAX_WINDOW_ATTEMPTS,
    CapLimit,
    DecidedWindow,
    FailedWindows,
    LedgerRow,
    RunKind,
    RunRecord,
    RunStatus,
    RunTotals,
    SentWindowMeans,
    WindowLabel,
    WindowOutcome,
    WindowRecord,
    capped_runs_since,
    cost_per_token,
    decided_window_starts,
    failed_window_count,
    failed_windows,
    finish_run,
    grid_floor,
    late_windows,
    ledger_rows,
    recent_runs,
    record_run_totals,
    reopen_capped_windows,
    reopen_failed_windows,
    run_cost_since,
    run_record,
    sent_window_means,
    sent_windows_since,
    start_run,
    window_record,
    windows_to_do,
)
from computer_history.store.classification.projects import (
    ListedProject,
    ProjectStatus,
    ProposedProject,
    add_proposed_project,
    listed_projects,
    project_for_name,
)
from computer_history.store.classification.work_types import (
    ActiveWorkType,
    NewWorkType,
    active_work_types,
    add_work_types,
    work_type_names,
)

__all__ = [
    "CLASSIFICATION_WINDOW",
    "MAX_BLOCK_TAGS",
    "MAX_WINDOW_ATTEMPTS",
    "ActiveWorkType",
    "BootstrapRelabel",
    "CallCounts",
    "CapLimit",
    "ClassificationCall",
    "DecidedWindow",
    "FailedWindows",
    "LedgerRow",
    "ListedProject",
    "NewWorkType",
    "ProjectStatus",
    "ProposedProject",
    "RunKind",
    "RunRecord",
    "RunStatus",
    "RunTotals",
    "SentWindowMeans",
    "StoredBlock",
    "StoredCall",
    "WindowLabel",
    "WindowOutcome",
    "WindowRecord",
    "active_work_types",
    "add_proposed_project",
    "add_work_types",
    "blocks_between",
    "bootstrap_done_from",
    "bootstrap_relabel",
    "capped_runs_since",
    "cost_per_token",
    "decided_window_starts",
    "failed_window_count",
    "failed_windows",
    "finish_run",
    "grid_floor",
    "insert_call",
    "late_windows",
    "ledger_rows",
    "listed_projects",
    "project_for_name",
    "prune_calls",
    "queue_bootstrap",
    "recent_runs",
    "record_correction",
    "record_run_totals",
    "record_windows",
    "relabel_extent",
    "relabel_windows",
    "reopen_capped_windows",
    "reopen_failed_windows",
    "run_call_counts",
    "run_cost_since",
    "run_record",
    "sent_window_means",
    "sent_windows_since",
    "start_bootstrap",
    "start_run",
    "window_calls",
    "window_record",
    "windows_to_do",
    "work_type_names",
]
