"""The SQLite store, the only package that knows SQL.

open_store           -> connect / connect_readonly, migrate
insert_observations  -> observations + longest lengths + signals + ingest progress, one transaction;
                        first_observation_at, where a source's history begins
rebuild_signals      -> signals re-projected from stored observations, and their projection version;
                        signals_between, the signals over a span
status, screenshots  -> read queries
projects, work_types -> the projects and work types a window may be labelled with
ledger               -> the classified frontier (one row per decided classification window,
                        its window label) and classification_runs
blocks               -> record_windows: ledger rows + blocks rebuilt from window labels, one
                        transaction; blocks_between for the timeline
backup, contents -> copies and digests
paths, spool_hold    -> database location, live-folder refusal, atomic swaps, the spool hold file
"""

from computer_history.store.backup import (
    DatabaseCopy,
    DatabaseExists,
    DatabaseInUse,
    backup_database,
    restore_database,
    snapshot_database,
)
from computer_history.store.blocks import blocks_between, record_windows
from computer_history.store.contents import content_digest
from computer_history.store.db import (
    Migration,
    connect,
    connect_immutable,
    load_migrations,
    migrate,
    schema_version,
    stored_schema_version,
    supported_version,
    transaction,
)
from computer_history.store.ledger import (
    CLASSIFICATION_WINDOW,
    DecidedWindow,
    LedgerRow,
    RunStatus,
    RunTotals,
    WindowLabel,
    WindowOutcome,
    decided_window_starts,
    finish_run,
    ledger_rows,
    start_run,
)
from computer_history.store.observations import (
    InsertResult,
    Observation,
    first_observation_at,
    insert_observations,
)
from computer_history.store.opening import OpenedStore, Purpose, StoreState, open_store
from computer_history.store.paths import (
    DATABASE_NAME,
    DB_ENV_VAR,
    DEV_FOLDER_NAME,
    INSTALL_MARKER_NAME,
    LIVE_FOLDER_NAME,
    SHORT_COMMIT_LENGTH,
    VERSIONS_FOLDER_NAME,
    LiveDatabaseRefused,
    Profile,
    RunningCode,
    configured_db_path,
    data_folder,
    default_db_path,
    existing_database_files,
    live_folder,
    refuse_live,
    refuse_live_in_dev,
    replace_atomically,
    resolve_db_path,
    resolve_dev_db_path,
    running_code,
    sidecars,
    swap_directory,
)
from computer_history.store.progress import Progress, ProgressUpdate, get_progress
from computer_history.store.projects import ListedProject, ProjectStatus, listed_projects
from computer_history.store.screenshots import (
    SCREENSHOT_STATUS_INDEX,
    first_screenshot_at,
    newest_screenshot,
    screenshot_totals,
)
from computer_history.store.signals import (
    Projector,
    RebuildAborted,
    RebuildDatabaseError,
    RebuildResult,
    Signal,
    SignalSpan,
    UnclaimedSource,
    projection_version,
    rebuild_signals,
    signals_between,
)
from computer_history.store.spool_hold import SpoolHold, spool_hold_path
from computer_history.store.status import (
    MIN_GAP_SECONDS,
    STATUS_WINDOW,
    Gap,
    SourceCoverage,
    SourceSummary,
    find_gaps,
    latest_payload_value,
    payload_values,
    source_summary,
    status_reads,
    table_counts,
)
from computer_history.store.timefmt import to_utc, utc_iso
from computer_history.store.work_types import ActiveWorkType, active_work_types

__all__ = [
    "CLASSIFICATION_WINDOW",
    "DATABASE_NAME",
    "DB_ENV_VAR",
    "DEV_FOLDER_NAME",
    "INSTALL_MARKER_NAME",
    "LIVE_FOLDER_NAME",
    "MIN_GAP_SECONDS",
    "SCREENSHOT_STATUS_INDEX",
    "SHORT_COMMIT_LENGTH",
    "STATUS_WINDOW",
    "VERSIONS_FOLDER_NAME",
    "ActiveWorkType",
    "DatabaseCopy",
    "DatabaseExists",
    "DatabaseInUse",
    "DecidedWindow",
    "Gap",
    "InsertResult",
    "LedgerRow",
    "ListedProject",
    "LiveDatabaseRefused",
    "Migration",
    "Observation",
    "OpenedStore",
    "Profile",
    "Progress",
    "ProgressUpdate",
    "ProjectStatus",
    "Projector",
    "Purpose",
    "RebuildAborted",
    "RebuildDatabaseError",
    "RebuildResult",
    "RunStatus",
    "RunTotals",
    "RunningCode",
    "Signal",
    "SignalSpan",
    "SourceCoverage",
    "SourceSummary",
    "SpoolHold",
    "StoreState",
    "UnclaimedSource",
    "WindowLabel",
    "WindowOutcome",
    "active_work_types",
    "backup_database",
    "blocks_between",
    "configured_db_path",
    "connect",
    "connect_immutable",
    "content_digest",
    "data_folder",
    "decided_window_starts",
    "default_db_path",
    "existing_database_files",
    "find_gaps",
    "finish_run",
    "first_observation_at",
    "first_screenshot_at",
    "get_progress",
    "insert_observations",
    "latest_payload_value",
    "ledger_rows",
    "listed_projects",
    "live_folder",
    "load_migrations",
    "migrate",
    "newest_screenshot",
    "open_store",
    "payload_values",
    "projection_version",
    "rebuild_signals",
    "record_windows",
    "refuse_live",
    "refuse_live_in_dev",
    "replace_atomically",
    "resolve_db_path",
    "resolve_dev_db_path",
    "restore_database",
    "running_code",
    "schema_version",
    "screenshot_totals",
    "sidecars",
    "signals_between",
    "snapshot_database",
    "source_summary",
    "spool_hold_path",
    "start_run",
    "status_reads",
    "stored_schema_version",
    "supported_version",
    "swap_directory",
    "table_counts",
    "to_utc",
    "transaction",
    "utc_iso",
]
