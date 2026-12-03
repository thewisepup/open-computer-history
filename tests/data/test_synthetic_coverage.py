"""The synthetic datasets keep up with every stream, table and timeline field."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import MISSING, fields, replace
from datetime import UTC, datetime, timedelta
from enum import Enum

import pytest

from computer_history import store
from computer_history.sources import KNOWN_SOURCES
from computer_history.sources.activitywatch import WINDOW_SOURCE
from computer_history.store import source_summary, table_counts
from computer_history.synthetic import (
    RENDERERS,
    CachedDataset,
    DatasetInputs,
    Fault,
    FaultKind,
    Stretch,
    StretchKind,
    Timeline,
    cached_dataset,
    open_cached,
)
from computer_history.synthetic.build import render_sources
from computer_history.synthetic.manifest import true_answers

TABLE_EXEMPTIONS: Mapping[str, str] = {
    "projects": "classify --once writes proposed projects, and the synthetic datasets run no"
    " classification until synthetic coverage for classification (#296)",
    "work_types": "only work-types add fills it (insert_work_types, checked against"
    " work_type_names), and the synthetic datasets add no work types until synthetic coverage"
    " for classification (#296)",
    "blocks": "classification (M5) assembles blocks; nothing fills it until M5",
    "block_tags": "classification (M5) tags blocks; nothing fills it until M5",
    "classification_runs": "classification (M5) records its runs; nothing fills it until M5",
    "classification_windows": "the classification ledger, read back by ledger_rows and"
    " labelled_time_since: synthetic coverage for classification (#296) fills it",
    "classification_calls": "classify --once writes one row per model call, and the synthetic"
    " datasets run no classification until synthetic coverage for classification (#296)",
    "bootstrap_relabel": "only the first work-types add queues the bootstrap re-label, and the"
    " synthetic datasets add no work types until synthetic coverage for classification (#296);"
    " checked in tests/unit/test_bootstrap_relabel.py",
    "reviews": "the weekly review (M7) stores reviews; nothing fills it until M7",
    "suggestions": "the weekly review (M7) stores suggestions; nothing fills it until M7",
}
STORE_FUNCTION_EXEMPTIONS: Mapping[str, tuple[str, str]] = {
    "insert_call": (
        "classification_calls",
        "writes the call audit; its rows and each call's fields are checked in"
        " tests/unit/test_classify_audit.py until synthetic classification (#296) makes calls",
    ),
    "prune_calls": (
        "classification_calls",
        "deletes calls by age, which a synthetic dataset's fixed history never reaches; the"
        " age boundary is checked in tests/unit/test_classify_audit.py",
    ),
    "window_calls": (
        "classification_calls",
        "reads the call audit, empty in every synthetic dataset until #296; classify inspect's"
        " output is checked in tests/unit/test_classify_audit.py",
    ),
    "run_call_counts": (
        "classification_calls",
        "counts the call audit, empty in every synthetic dataset until #296; classify runs'"
        " output is checked in tests/unit/test_classify_audit.py",
    ),
    "window_record": (
        "classification_windows",
        "reads the classification ledger, empty in every synthetic dataset until #296",
    ),
    "failed_windows": (
        "classification_windows",
        "counts the ledger's failed windows with no attempts left, empty in every synthetic"
        " dataset until #296; status's line for them is checked in"
        " tests/unit/test_classify_unattended.py",
    ),
    "late_windows": (
        "classification_windows",
        "reads the classification ledger's missing streams against late observations, both"
        " empty in every synthetic dataset until #296 (whose messy scenario has ActivityWatch"
        " down and late spool files); checked in tests/unit/test_classify_windows.py",
    ),
    "queue_bootstrap": (
        "bootstrap_relabel",
        "queues the bootstrap re-label from work-types add; checked in"
        " tests/unit/test_bootstrap_relabel.py until #296 adds work types",
    ),
    "bootstrap_relabel": (
        "bootstrap_relabel",
        "reads the bootstrap re-label, empty in every synthetic dataset until #296",
    ),
    "start_bootstrap": (
        "bootstrap_relabel",
        "starts the queued bootstrap re-label in a classification run; checked in"
        " tests/unit/test_bootstrap_relabel.py",
    ),
    "bootstrap_done_from": (
        "bootstrap_relabel",
        "moves the bootstrap re-label's progress; checked in tests/unit/test_bootstrap_relabel.py",
    ),
    "relabel_extent": (
        "classification_windows",
        "counts the classification ledger's labelled windows outside corrected blocks, empty in"
        " every synthetic dataset until #296; checked in tests/unit/test_bootstrap_relabel.py",
    ),
    "sent_windows_since": (
        "classification_windows",
        "counts the classification ledger's windows sent in the last week, empty in every"
        " synthetic dataset until #296; the re-label reserve it feeds is checked in"
        " tests/unit/test_bootstrap_relabel.py",
    ),
    "relabel_windows": (
        "classification_windows",
        "reads the classification ledger's labelled windows outside corrected blocks, empty in"
        " every synthetic dataset until #296; checked in tests/unit/test_bootstrap_relabel.py",
    ),
    "record_correction": (
        "blocks",
        "writes a corrected block, which only corrections (M6) make; checked in"
        " tests/unit/test_corrected_blocks.py",
    ),
    "run_record": (
        "classification_runs",
        "reads classification runs, empty in every synthetic dataset until #296",
    ),
    "recent_runs": (
        "classification_runs",
        "reads classification runs, empty in every synthetic dataset until #296",
    ),
}
FIELD_EXEMPTIONS: Mapping[tuple[type, str], str] = {
    (Stretch, "work_type"): "a classifier-eval label the manifest records once M5 needs it",
}
PROBES: Mapping[tuple[type, str], object] = {
    (Fault, "sources"): (WINDOW_SOURCE,),
}
REQUIRED_FIELDS = {"start", "end", "kind"}

T0 = datetime(2026, 1, 5, 17, 0, tzinfo=UTC)


def at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


REVIEW = Stretch(
    at(0),
    at(5),
    app="Google Chrome",
    title="Pull request #1",
    url="https://github.com/acme/api/pull/1",
    text="def total(): return 1",
    project="api",
    work_type="review",
)
PROBED_STRETCH = 1
PROBED_FAULT = 0
PROBE_TIMELINE = Timeline(
    T0,
    at(30),
    "UTC",
    (
        REVIEW,
        replace(REVIEW, start=at(5), end=at(10)),
        Stretch(at(10), at(20), app="Cursor", title="main.py", text="print(1)", project="api"),
        Stretch(at(20), at(30), kind=StretchKind.ASLEEP),
    ),
    (Fault(at(12), at(14), FaultKind.AW_DOWN),),
)


DAY = DatasetInputs("developer", "messy", "day", 1)


@pytest.fixture(scope="module")
def day(tmp_path_factory: pytest.TempPathFactory) -> CachedDataset:
    return cached_dataset(DAY, tmp_path_factory.mktemp("cache"))


def test_every_stream_a_source_projects_has_a_renderer(day: CachedDataset) -> None:
    projected = {stream for source in KNOWN_SOURCES for stream in source.projectors}
    claims = Counter(stream for renderer in RENDERERS for stream in renderer.streams)
    rendered = {stream: renderer.name for renderer in RENDERERS for stream in renderer.streams}
    conn = open_cached(day)
    try:
        stored = {row.source: row.observation_count for row in source_summary(conn)}
    finally:
        conn.close()

    shared = sorted(stream for stream, count in claims.items() if count > 1)
    assert not shared, f"more than one renderer feeds {shared}: give each stream one renderer"
    missing = sorted(projected - rendered.keys())
    assert not missing, (
        f"no renderer feeds {missing}: write one and add it to RENDERERS in synthetic/build.py"
    )
    stale = sorted(rendered.keys() - projected)
    assert not stale, f"renderers feed {stale}, which no source in KNOWN_SOURCES projects"
    empty = sorted(stream for stream in projected if not stored.get(stream))
    assert not empty, (
        f"the {DAY.tier} dataset stores no observations of {empty}: ingest kept"
        f" nothing the {', '.join(rendered[s] for s in empty)} renderer wrote for it"
    )


def test_every_table_holds_rows_or_has_an_exemption(day: CachedDataset) -> None:
    conn = open_cached(day)
    try:
        counts = table_counts(conn)
    finally:
        conn.close()

    empty = sorted(t for t, n in counts.items() if not n and t not in TABLE_EXEMPTIONS)
    assert not empty, (
        f"the {DAY.tier} dataset leaves {empty} empty: render the data ingest fills "
        "them from, or exempt each in TABLE_EXEMPTIONS with a reason"
    )
    stale = sorted(t for t in TABLE_EXEMPTIONS if counts.get(t, 0) or t not in counts)
    assert not stale, f"remove {stale} from TABLE_EXEMPTIONS: each now holds rows or is gone"


def test_every_store_function_exemption_names_a_public_function_of_an_exempt_table() -> None:
    unknown = sorted(name for name in STORE_FUNCTION_EXEMPTIONS if name not in store.__all__)
    assert not unknown, f"remove {unknown} from STORE_FUNCTION_EXEMPTIONS: no such store function"
    filled = sorted(
        name
        for name, (table, _) in STORE_FUNCTION_EXEMPTIONS.items()
        if table not in TABLE_EXEMPTIONS
    )
    assert not filled, (
        f"the synthetic datasets now fill the tables {filled} read or write: check their answers"
        " against the manifest and remove them from STORE_FUNCTION_EXEMPTIONS"
    )


def _default_fields(cls: type) -> list[str]:
    return [
        f.name for f in fields(cls) if f.default is not MISSING or f.default_factory is not MISSING
    ]


@pytest.mark.parametrize("cls", [Stretch, Fault], ids=lambda cls: cls.__name__)
def test_every_timeline_field_beyond_start_end_and_kind_has_a_default(cls: type) -> None:
    required = {f.name for f in fields(cls)} - set(_default_fields(cls))

    assert required <= REQUIRED_FIELDS, (
        f"give {cls.__name__}.{', '.join(sorted(required - REQUIRED_FIELDS))} a default, "
        "so personas and scenarios that never set it keep working"
    )


def _changed(cls: type, name: str, value: object) -> object:
    if (cls, name) in PROBES:
        return PROBES[cls, name]
    if isinstance(value, bool):
        return not value
    if isinstance(value, Enum):
        members = list(type(value))
        return members[(members.index(value) + 1) % len(members)]
    if isinstance(value, int | float):
        return value + 1
    if isinstance(value, str):
        return f"{value} changed"
    if value is None:
        return "changed"
    raise AssertionError(f"no way to change {cls.__name__}.{name}: add a value to PROBES")


def _probe(cls: type, name: str) -> Timeline:
    if cls is Stretch:
        stretches = list(PROBE_TIMELINE.stretches)
        target = stretches[PROBED_STRETCH]
        value = _changed(cls, name, getattr(target, name))
        stretches[PROBED_STRETCH] = replace(target, **{name: value})
        return replace(PROBE_TIMELINE, stretches=tuple(stretches))
    faults = list(PROBE_TIMELINE.faults)
    target = faults[PROBED_FAULT]
    faults[PROBED_FAULT] = replace(target, **{name: _changed(cls, name, getattr(target, name))})
    return replace(PROBE_TIMELINE, faults=tuple(faults))


def _outputs(timeline: Timeline) -> tuple[Mapping[str, object], object]:
    rendered = render_sources(timeline, seed=1)
    return rendered, true_answers(None, timeline, rendered.values(), content_digest="")


def _outputs_change(before: Timeline, after: Timeline) -> bool:
    return _outputs(before) != _outputs(after)


def test_rendering_the_same_timeline_twice_compares_equal() -> None:
    assert _outputs(PROBE_TIMELINE) == _outputs(PROBE_TIMELINE), (
        "a renderer's output must compare by value, or the field check below cannot see changes"
    )


TIMELINE_FIELDS = [
    (cls, f.name) for cls in (Stretch, Fault) for f in fields(cls) if f.name not in ("start", "end")
]


def test_every_exemption_and_probe_names_a_timeline_field() -> None:
    stale = sorted(
        f"{c.__name__}.{n}" for c, n in {*FIELD_EXEMPTIONS, *PROBES} - {*TIMELINE_FIELDS}
    )
    assert not stale, f"remove {stale} from FIELD_EXEMPTIONS or PROBES: no such field"


@pytest.mark.parametrize(
    ("cls", "name"), TIMELINE_FIELDS, ids=[f"{c.__name__}.{n}" for c, n in TIMELINE_FIELDS]
)
def test_changing_a_timeline_field_changes_a_renderer_or_the_manifest(cls: type, name: str) -> None:
    moved = _outputs_change(PROBE_TIMELINE, _probe(cls, name))
    reason = FIELD_EXEMPTIONS.get((cls, name))

    if reason is not None:
        assert not moved, f"{cls.__name__}.{name} is now rendered: remove it from FIELD_EXEMPTIONS"
        return
    assert moved, (
        f"changing {cls.__name__}.{name} changes no renderer's output and not the manifest: "
        "render it, record its truth in the manifest, or exempt it in FIELD_EXEMPTIONS"
    )


@pytest.mark.parametrize("kind", list(FaultKind), ids=lambda kind: kind.name)
def test_every_fault_kind_changes_a_renderer_or_the_manifest(kind: FaultKind) -> None:
    fault = replace(PROBE_TIMELINE.faults[PROBED_FAULT], kind=kind)

    assert _outputs_change(
        replace(PROBE_TIMELINE, faults=()), replace(PROBE_TIMELINE, faults=(fault,))
    ), f"a {kind.value} fault changes no renderer's output and not the manifest: render it"
