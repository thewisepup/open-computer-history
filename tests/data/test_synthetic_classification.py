"""Classification in the synthetic datasets: the runs the faults call for, checked against the
manifest's outcomes, blocks and runs."""

from __future__ import annotations

import json
import shutil
import sqlite3
from collections import Counter
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

import pytest
from shared_datasets import SharedDatasetLoader
from store_answers import expected_blocks, expected_outcomes, stored_blocks, stored_outcomes

from computer_history.classify.labels import NEW_PROJECT
from computer_history.classify.prompt import HANDLE_PREFIX
from computer_history.classify.proposals import MAX_PROPOSALS_PER_RUN
from computer_history.store import connect, connect_immutable
from computer_history.store.classification import (
    CLASSIFICATION_WINDOW,
    CallCounts,
    CapLimit,
    ProjectStatus,
    RunKind,
    RunRecord,
    RunStatus,
    StoredCall,
    WindowOutcome,
    blocks_between,
    cost_per_token,
    failed_windows,
    grid_floor,
    late_windows,
    listed_projects,
    prune_calls,
    recent_runs,
    record_correction,
    relabel_extent,
    relabel_windows,
    run_call_counts,
    run_record,
    sent_windows_since,
    window_calls,
    window_record,
)
from computer_history.store.classification.blocks import BlockStatus
from computer_history.synthetic import Dataset, DatasetInputs, FaultKind, build_dataset
from computer_history.synthetic.answer_key import spelled
from computer_history.synthetic.runs import RunReason
from computer_history.synthetic.timeline import AFFECTED_STREAMS
from computer_history.text import match_key

MESSY_DAY = DatasetInputs("developer", "messy", "day", 1)
TYPICAL_DAY = DatasetInputs("developer", "typical", "day", 1)
ACTIVITYWATCH = tuple(sorted(AFFECTED_STREAMS[FaultKind.AW_DOWN]))


@pytest.fixture(scope="module")
def messy(tmp_path_factory: pytest.TempPathFactory) -> Dataset:
    return build_dataset(MESSY_DAY, tmp_path_factory.mktemp("messy"))


@pytest.fixture
def conn(messy: Dataset) -> Iterator[sqlite3.Connection]:
    opened = connect_immutable(messy.db_path)
    yield opened
    opened.close()


@pytest.fixture
def scratch(messy: Dataset, tmp_path: Path) -> Iterator[sqlite3.Connection]:
    copy = tmp_path / messy.db_path.name
    shutil.copyfile(messy.db_path, copy)
    opened = connect(copy)
    yield opened
    opened.close()


def _runs(conn: sqlite3.Connection) -> list[RunRecord]:
    return list(reversed(recent_runs(conn, 100)))


def _run_of(conn: sqlite3.Connection, dataset: Dataset, reason: RunReason) -> RunRecord:
    reasons = [run.reason for run in dataset.manifest.classification.runs]
    return _runs(conn)[reasons.index(reason)]


def _fault(dataset: Dataset, kind: FaultKind) -> tuple[datetime, datetime]:
    [fault] = dataset.timeline.faults_of(kind)
    return fault.start, fault.end


def _windows(start: datetime, end: datetime) -> list[datetime]:
    """The whole windows between the instants."""
    at, found = grid_floor(start), list[datetime]()
    if at < start:
        at += CLASSIFICATION_WINDOW
    while at + CLASSIFICATION_WINDOW <= end:
        found.append(at)
        at += CLASSIFICATION_WINDOW
    return found


def _calls(conn: sqlite3.Connection, dataset: Dataset) -> list[StoredCall]:
    found = {
        call.id: call
        for at in expected_outcomes(dataset.manifest)
        for call in window_calls(conn, at)
    }
    return [found[key] for key in sorted(found)]


def _replied_labels(calls: list[StoredCall]) -> list[dict[str, object]]:
    return [
        label
        for call in calls
        if call.call.reply is not None
        for label in json.loads(call.call.reply)["labels"]
    ]


def test_each_ledger_row_has_the_manifest_outcome_and_its_block_label(
    messy: Dataset, conn: sqlite3.Connection
) -> None:
    outcomes = expected_outcomes(messy.manifest)
    labels = {
        at: (block.project, block.work_type)
        for block in messy.manifest.classification.blocks
        for at in _windows(block.start, block.end)
    }

    assert stored_outcomes(conn, messy.manifest) == outcomes
    for at, outcome in outcomes.items():
        record = window_record(conn, at)
        assert record is not None and record.outcome is outcome
        named = None if record.project is None else match_key(record.project)
        assert labels.get(at) == ((named, record.work_type) if record.label else None)
    assert failed_windows(conn) is None


def test_the_blocks_are_the_manifest_blocks(messy: Dataset, conn: sqlite3.Connection) -> None:
    blocks = stored_blocks(conn, messy.manifest)

    assert blocks == expected_blocks(messy.manifest)
    assert any(block.project is None for block in blocks)
    typed = {block.work_type for block in blocks} - {None}
    assert typed == set(messy.manifest.classification.work_types)


def test_each_run_the_faults_call_for_is_recorded_with_the_calls_it_made(
    messy: Dataset, conn: sqlite3.Connection
) -> None:
    runs = _runs(conn)
    expected = messy.manifest.classification.runs
    counts = run_call_counts(conn, messy.manifest.start)
    calls = _calls(conn, messy)

    assert [run.reason for run in expected] == list(RunReason)
    assert [(run.started_at, run.status) for run in runs] == [
        (run.at, RunStatus.CAPPED if run.capped else RunStatus.COMPLETED) for run in expected
    ]
    assert all(run_record(conn, run.id) == run for run in runs)
    assert recent_runs(conn, len(runs) + 1, RunKind.CLASSIFY) == runs[::-1]
    assert recent_runs(conn, len(runs) + 1, RunKind.SUGGEST) == []
    cost = sum(run.totals.cost for run in runs)
    tokens = sum(run.totals.input_tokens + run.totals.output_tokens for run in runs)
    assert cost_per_token(conn, None) == pytest.approx(cost / tokens)
    assert counts == {
        run_id: CallCounts(n, 0, n)
        for run_id, n in Counter(call.call.run_id for call in calls).items()
    }
    replayed, answered = messy.classify_runs.replayed, messy.classify_runs.answered_from_key
    assert sum(len(call.call.window_starts) for call in calls) == replayed + answered
    assert messy.manifest.classification.answered_from_key == answered
    assert messy.manifest.classification.replayed == replayed
    for at, outcome in expected_outcomes(messy.manifest).items():
        record = window_record(conn, at)
        assert record is not None
        deciding = [c for c in window_calls(conn, at) if c.call.run_id == record.run_id]
        assert len(deciding) == (outcome is WindowOutcome.LABELLED)


def test_windows_taken_while_activitywatch_was_stalled_keep_it_as_missing(
    messy: Dataset, conn: sqlite3.Connection
) -> None:
    down, _ = _fault(messy, FaultKind.AW_DOWN)
    stalled = _run_of(conn, messy, RunReason.STALLED)
    records = [window_record(conn, at) for at in _windows(down, stalled.range_end)]

    assert records
    assert {(r.run_id, r.missing_streams) for r in records if r} == {(stalled.id, ACTIVITYWATCH)}
    assert WindowOutcome.LABELLED in {r.outcome for r in records if r}


def test_a_closed_lid_leaves_its_windows_unobserved_and_no_block_over_them(
    messy: Dataset, conn: sqlite3.Connection
) -> None:
    outcomes = expected_outcomes(messy.manifest)
    asleep = [s for s in messy.timeline.stretches if not s.active]
    inside = [[at for at in _windows(s.start, s.end) if at in outcomes] for s in asleep]

    assert any(inside)
    for found in inside:
        for at in found:
            record = window_record(conn, at)
            assert record is not None and record.outcome is WindowOutcome.UNOBSERVED
        if found:
            assert blocks_between(conn, found[0], found[-1] + CLASSIFICATION_WINDOW) == []


def test_windows_the_unread_spool_left_without_captures_are_labelled_again_once_it_is_read(
    messy: Dataset, conn: sqlite3.Connection
) -> None:
    unread, _ = _fault(messy, FaultKind.SPOOL_UNREAD)
    late = _run_of(conn, messy, RunReason.SPOOL_LATE)
    redone = []
    for at in _windows(unread, late.range_end):
        runs = [call.call.run_id for call in window_calls(conn, at)]
        record = window_record(conn, at)
        if late.id in runs and record is not None and record.run_id != late.id:
            redone.append(record)

    assert redone
    assert {r.missing_streams for r in redone} == {()}
    assert {r.outcome for r in redone} == {WindowOutcome.LABELLED}
    assert late_windows(conn, messy.manifest.start, messy.now) == []


def test_the_capped_run_sent_nothing_and_a_later_run_labelled_what_it_capped(
    messy: Dataset, conn: sqlite3.Connection
) -> None:
    capped = _run_of(conn, messy, RunReason.CAPPED)
    final = _run_of(conn, messy, RunReason.FINAL)

    assert (capped.status, capped.error) == (RunStatus.CAPPED, CapLimit.DAILY.value)
    assert capped.totals.windows[WindowOutcome.CAPPED] > 0
    assert capped.totals.windows[WindowOutcome.LABELLED] == 0 and capped.totals.cost == 0
    assert capped.id not in run_call_counts(conn, messy.manifest.start)
    [notified] = messy.classify_runs.notifications
    assert "daily spend cap is reached" in notified
    assert (
        final.totals.windows[WindowOutcome.LABELLED] >= capped.totals.windows[WindowOutcome.CAPPED]
    )


def test_each_project_has_one_row_whichever_spelling_proposed_it(
    messy: Dataset, conn: sqlite3.Connection
) -> None:
    projects = listed_projects(conn)
    keys = {b.project for b in messy.manifest.classification.blocks if b.project is not None}
    labels = _replied_labels(_calls(conn, messy))
    proposed = [label for label in labels if label["project"] == NEW_PROJECT]
    created = Counter(row[0] for row in conn.execute("SELECT created_at FROM projects"))

    assert sorted(match_key(p.name) for p in projects) == sorted(keys)
    assert {p.status for p in projects} == {ProjectStatus.PROPOSED}
    assert len(proposed) > len(projects)
    assert max(created.values()) <= MAX_PROPOSALS_PER_RUN
    assert any(str(label["project"]).startswith(HANDLE_PREFIX) for label in labels)
    start = messy.manifest.start
    assert {p.name for p in projects} <= {
        spelled(name, start + CLASSIFICATION_WINDOW * i)
        for name in {s.project for s in messy.timeline.stretches if s.project}
        for i in (0, 1)
    }


def test_a_correction_is_a_wall_the_blocks_are_rebuilt_around_with_new_ids(
    messy: Dataset, scratch: sqlite3.Connection
) -> None:
    long = next(
        b
        for b in messy.manifest.classification.blocks
        if b.end - b.start >= 3 * CLASSIFICATION_WINDOW
    )
    before = blocks_between(scratch, messy.manifest.start, messy.now)
    wall = (long.start + CLASSIFICATION_WINDOW, long.start + 2 * CLASSIFICATION_WINDOW)

    corrected = record_correction(
        scratch, *wall, project_id=None, work_type_id=None, tags=("corrected",), now=messy.now
    )

    after = blocks_between(scratch, messy.manifest.start, messy.now)
    kept = {b.id for b in before} & {b.id for b in after}
    rebuilt = [b for b in after if b.id not in kept and b.id != corrected]
    around = blocks_between(scratch, long.start, long.end)
    assert [(b.started_at, b.ended_at, b.status) for b in around] == [
        (long.start, wall[0], BlockStatus.AUTO),
        (*wall, BlockStatus.CORRECTED),
        (wall[1], long.end, BlockStatus.AUTO),
    ]
    assert rebuilt and min(b.id for b in rebuilt) > max(b.id for b in before)
    assert corrected > max(b.id for b in before)
    assert not [
        b
        for b in after
        if b.status is BlockStatus.AUTO and b.started_at < wall[1] and b.ended_at > wall[0]
    ]


def test_pruning_calls_keeps_only_the_calls_made_since(
    messy: Dataset, scratch: sqlite3.Connection
) -> None:
    final = _run_of(scratch, messy, RunReason.FINAL)
    counts = run_call_counts(scratch, messy.manifest.start)

    pruned = prune_calls(scratch, final.started_at)

    assert pruned == sum(c.calls for run_id, c in counts.items() if run_id != final.id)
    assert run_call_counts(scratch, messy.manifest.start) == {final.id: counts[final.id]}


def test_a_dataset_with_no_faults_is_classified_by_the_final_run_alone(
    shared_dataset: SharedDatasetLoader,
) -> None:
    dataset = shared_dataset(TYPICAL_DAY)
    conn = connect_immutable(dataset.db_path)
    try:
        runs = _runs(conn)
        outcomes = stored_outcomes(conn, dataset.manifest)
        blocks = stored_blocks(conn, dataset.manifest)
    finally:
        conn.close()

    assert [(run.started_at, run.status) for run in runs] == [(dataset.now, RunStatus.COMPLETED)]
    assert outcomes == expected_outcomes(dataset.manifest)
    assert blocks == expected_blocks(dataset.manifest)


def test_a_re_label_takes_every_labelled_window_and_the_week_sent_counts_failed_ones_too(
    messy: Dataset, conn: sqlite3.Connection
) -> None:
    outcomes = sorted(expected_outcomes(messy.manifest).items())
    labelled = [at for at, outcome in outcomes if outcome is WindowOutcome.LABELLED]
    sent = [
        at for at, outcome in outcomes if outcome in (WindowOutcome.LABELLED, WindowOutcome.FAILED)
    ]
    final = _run_of(conn, messy, RunReason.FINAL)
    span = (messy.manifest.start - CLASSIFICATION_WINDOW, messy.now)

    for extent in (relabel_extent(conn), relabel_extent(conn, final.id)):
        assert (extent.windows, extent.oldest) == (len(labelled), labelled[0])
    assert [w.start for w in relabel_windows(conn, final.id, *span)] == labelled
    week = sent_windows_since(conn, span[0])
    assert (week.count, week.earliest) == (len(sent), sent[0])
