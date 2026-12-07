from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import cast

from computer_history.classify import (
    AppTime,
    CapturedText,
    TextKind,
    WindowActivity,
    window_key,
)
from computer_history.failures import CommandFailed
from computer_history.store import Profile, data_folder, replace_atomically
from computer_history.store.classification import ActiveWorkType, ListedProject, ProjectStatus

FILE_KIND = "labelled-windows"
FILE_FORMAT = 1
EVAL_FOLDER_NAME = "eval"
SYNTHETIC_WINDOWS_NAME = "synthetic_windows.json"


class WindowSource(Enum):
    REAL = "real"
    SYNTHETIC = "synthetic"


class WindowFileRefused(CommandFailed):
    """A labelled-window file that can't be read, isn't one, or holds real windows outside dev's
    eval folder."""


@dataclass(frozen=True)
class WindowLabel:
    """The project and work type a person checked for a window, None for none."""

    project: str | None
    work_type: str | None


@dataclass(frozen=True)
class LabelledWindow:
    """One classification window as the digest reads it, with its label and what makes it hard."""

    activity: WindowActivity
    captures: tuple[CapturedText, ...]
    label: WindowLabel
    note: str


@dataclass(frozen=True)
class WindowSet:
    """Labelled windows from one kind of work, with the projects and work types they were
    labelled from and the hidden projects no model is shown."""

    domain: str
    brief: str
    projects: tuple[ListedProject, ...]
    hidden: frozenset[str]
    work_types: tuple[ActiveWorkType, ...]
    windows: tuple[LabelledWindow, ...]

    def listed(self) -> tuple[ListedProject, ...]:
        return tuple(p for p in self.projects if p.name not in self.hidden)


@dataclass(frozen=True)
class WindowFile:
    path: Path
    source: WindowSource
    sets: tuple[WindowSet, ...]

    def windows(self) -> int:
        return sum(len(s.windows) for s in self.sets)


class _Invalid(Exception):
    pass


def eval_folder() -> Path:
    """Dev's eval folder, the only place real labelled windows are read from."""
    return data_folder(Profile.DEV) / EVAL_FOLDER_NAME


def synthetic_windows_path() -> Path:
    """The committed file of synthetic labelled windows."""
    return Path(__file__).with_name(SYNTHETIC_WINDOWS_NAME)


def is_real_window_file(text: str) -> bool:
    """Whether the text is a labelled-window file holding real windows."""
    try:
        found: object = json.loads(text)
    except ValueError:
        return False
    if not isinstance(found, dict):
        return False
    document = cast(Mapping[str, object], found)
    return document.get("kind") == FILE_KIND and document.get("source") == WindowSource.REAL.value


def read_window_files(paths: Sequence[Path]) -> list[WindowFile]:
    """Each labelled-window file once, however its path was written."""
    return [read_window_file(path) for path in {path.resolve(): path for path in paths}.values()]


def read_window_file(path: Path) -> WindowFile:
    """The labelled windows in the file, refusing one that is malformed or that holds real
    windows outside dev's eval folder."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise WindowFileRefused(f"could not read {path}: {exc}") from None
    try:
        found: object = json.loads(text)
        document = _object(found, "the file")
        if document.get("kind") != FILE_KIND or document.get("format") != FILE_FORMAT:
            raise _Invalid(f'not a labelled-window file (kind "{FILE_KIND}", format {FILE_FORMAT})')
        source = _source(document.get("source"))
    except ValueError as exc:
        raise WindowFileRefused(f"{path} is not JSON: {exc}") from None
    except _Invalid as exc:
        raise WindowFileRefused(f"{path}: {exc}") from None
    folder = eval_folder()
    if source is WindowSource.REAL and not path.resolve().is_relative_to(folder.resolve()):
        raise WindowFileRefused(
            f"{path} holds real labelled windows, which are read only from {folder}"
        )
    try:
        sets = tuple(
            _window_set(_object(item, f"sets[{i}]"), f"sets[{i}]")
            for i, item in enumerate(_list(document, "sets", "the file"))
        )
    except _Invalid as exc:
        raise WindowFileRefused(f"{path}: {exc}") from None
    return WindowFile(path, source, sets)


def window_sets(found: object) -> tuple[WindowSet, ...]:
    """The window sets of a labelled-window document already in memory."""
    try:
        document = _object(found, "the document")
        return tuple(
            _window_set(_object(item, f"sets[{i}]"), f"sets[{i}]")
            for i, item in enumerate(_list(document, "sets", "the document"))
        )
    except _Invalid as exc:
        raise WindowFileRefused(str(exc)) from None


def window_document(source: WindowSource, sets: Sequence[WindowSet]) -> dict[str, object]:
    """The labelled-window file's JSON document for the sets, in the shape it is read back from."""
    return {
        "kind": FILE_KIND,
        "format": FILE_FORMAT,
        "source": source.value,
        "sets": [_set_document(window_set) for window_set in sets],
    }


def write_window_file(path: Path, source: WindowSource, sets: Sequence[WindowSet]) -> None:
    """Replace the file with a labelled-window file holding the sets."""
    text = json.dumps(window_document(source, sets), indent=1, ensure_ascii=False) + "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    replace_atomically(path, lambda staged: staged.write_text(text, encoding="utf-8"))


def _set_document(window_set: WindowSet) -> dict[str, object]:
    return {
        "domain": window_set.domain,
        "brief": window_set.brief,
        "projects": [{"name": p.name, "description": p.description} for p in window_set.projects],
        "hidden_projects": sorted(window_set.hidden),
        "work_types": [
            {"name": w.name, "definition": w.definition, "includes": w.includes, "not": w.excludes}
            for w in window_set.work_types
        ],
        "windows": [_window_document(window) for window in window_set.windows],
    }


def _window_document(window: LabelledWindow) -> dict[str, object]:
    activity = window.activity
    return {
        "start": activity.start.isoformat(),
        "attended_seconds": activity.attended_seconds,
        "afk_seconds": activity.afk_seconds,
        "unobserved_seconds": activity.unobserved_seconds,
        "apps": [
            {"app": a.app, "seconds": a.seconds, "titles": a.titles, "urls": a.urls}
            for a in activity.apps
        ],
        "texts": [
            {"at": c.at.isoformat(), "app": c.app, "kind": c.kind.value, "text": c.text}
            for c in window.captures
        ],
        "label": {"project": window.label.project, "work_type": window.label.work_type},
        "note": window.note,
    }


def _source(value: object) -> WindowSource:
    for source in WindowSource:
        if value == source.value:
            return source
    raise _Invalid(f"source must be one of {', '.join(s.value for s in WindowSource)}")


def _window_set(found: Mapping[str, object], where: str) -> WindowSet:
    projects = tuple(
        ListedProject(
            id=i + 1,
            name=_text(item, "name", f"{where}.projects[{i}]"),
            description=_optional_text(item, "description", f"{where}.projects[{i}]"),
            status=ProjectStatus.CONFIRMED,
            description_by_model=False,
        )
        for i, item in enumerate(_objects(found, "projects", where))
    )
    work_types = tuple(
        ActiveWorkType(
            id=i + 1,
            name=_text(item, "name", f"{where}.work_types[{i}]"),
            definition=_optional_text(item, "definition", f"{where}.work_types[{i}]") or "",
            includes=_texts(item, "includes", f"{where}.work_types[{i}]"),
            excludes=_texts(item, "not", f"{where}.work_types[{i}]"),
        )
        for i, item in enumerate(_objects(found, "work_types", where))
    )
    names = {p.name for p in projects}
    hidden = frozenset(_texts(found, "hidden_projects", where))
    if unknown := sorted(hidden - names):
        raise _Invalid(f"{where}: hidden projects not among its projects: {', '.join(unknown)}")
    type_names = {w.name for w in work_types}
    windows: list[LabelledWindow] = []
    for i, item in enumerate(_objects(found, "windows", where)):
        window = _window(item, f"{where}.windows[{i}]", names, type_names)
        key = window_key(window.activity.start)
        if any(window_key(w.activity.start) == key for w in windows):
            raise _Invalid(f"{where}.windows[{i}]: a second window starting at the same time")
        windows.append(window)
    return WindowSet(
        domain=_text(found, "domain", where),
        brief=_optional_text(found, "brief", where) or "",
        projects=projects,
        hidden=hidden,
        work_types=work_types,
        windows=tuple(windows),
    )


def _window(
    found: Mapping[str, object], where: str, projects: set[str], work_types: set[str]
) -> LabelledWindow:
    start = _instant(found.get("start"), f"{where}.start")
    apps = tuple(
        AppTime(
            app=_text(item, "app", f"{where}.apps[{i}]"),
            seconds=_number(item, "seconds", f"{where}.apps[{i}]"),
            titles=_timed(item, "titles", f"{where}.apps[{i}]"),
            urls=_timed(item, "urls", f"{where}.apps[{i}]"),
        )
        for i, item in enumerate(_objects(found, "apps", where))
    )
    captures = tuple(
        CapturedText(
            at=_instant(item["at"], f"{where}.texts[{i}].at") if "at" in item else start,
            app=_text(item, "app", f"{where}.texts[{i}]"),
            kind=_kind(item.get("kind"), f"{where}.texts[{i}].kind"),
            text=_text(item, "text", f"{where}.texts[{i}]"),
        )
        for i, item in enumerate(_objects(found, "texts", where))
    )
    given = _object(found.get("label"), f"{where}.label")
    label = WindowLabel(
        _optional_text(given, "project", f"{where}.label"),
        _optional_text(given, "work_type", f"{where}.label"),
    )
    if label.project is not None and label.project not in projects:
        raise _Invalid(f"{where}.label: project {label.project!r} is not among the set's projects")
    if label.work_type is not None and label.work_type not in work_types:
        raise _Invalid(f"{where}.label: work type {label.work_type!r} is not among its work types")
    return LabelledWindow(
        WindowActivity(
            start=start,
            attended_seconds=_number(found, "attended_seconds", where),
            afk_seconds=_number(found, "afk_seconds", where),
            unobserved_seconds=_number(found, "unobserved_seconds", where),
            apps=apps,
            outcome=None,
            afk_spans=(),
        ),
        captures,
        label,
        _optional_text(found, "note", where) or "",
    )


def _kind(value: object, where: str) -> TextKind:
    for kind in TextKind:
        if value == kind.value:
            return kind
    raise _Invalid(f"{where} must be one of {', '.join(k.value for k in TextKind)}")


def _instant(value: object, where: str) -> datetime:
    if not isinstance(value, str):
        raise _Invalid(f"{where} must be an ISO 8601 time")
    try:
        instant = datetime.fromisoformat(value)
    except ValueError:
        raise _Invalid(f"{where} must be an ISO 8601 time") from None
    if instant.tzinfo is None:
        raise _Invalid(f"{where} must carry a time zone")
    return instant


def _object(value: object, where: str) -> Mapping[str, object]:
    if not isinstance(value, dict):
        raise _Invalid(f"{where} must be an object")
    return cast(Mapping[str, object], value)


def _list(found: Mapping[str, object], key: str, where: str) -> Sequence[object]:
    value = found.get(key, [])
    if not isinstance(value, list):
        raise _Invalid(f"{where}.{key} must be a list")
    return cast(list[object], value)


def _objects(found: Mapping[str, object], key: str, where: str) -> list[Mapping[str, object]]:
    return [_object(item, f"{where}.{key}[{i}]") for i, item in enumerate(_list(found, key, where))]


def _text(found: Mapping[str, object], key: str, where: str) -> str:
    value = found.get(key)
    if not isinstance(value, str) or not value.strip():
        raise _Invalid(f"{where}.{key} must be non-empty text")
    return value


def _optional_text(found: Mapping[str, object], key: str, where: str) -> str | None:
    value = found.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise _Invalid(f"{where}.{key} must be text or null")
    return value


def _texts(found: Mapping[str, object], key: str, where: str) -> tuple[str, ...]:
    items = _list(found, key, where)
    if not all(isinstance(item, str) for item in items):
        raise _Invalid(f"{where}.{key} must be a list of text")
    return tuple(cast(list[str], items))


def _number(found: Mapping[str, object], key: str, where: str) -> float:
    value = found.get(key)
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        raise _Invalid(f"{where}.{key} must be a number of seconds")
    return float(value)


def _timed(found: Mapping[str, object], key: str, where: str) -> tuple[tuple[str, float], ...]:
    timed: list[tuple[str, float]] = []
    for i, item in enumerate(_list(found, key, where)):
        pair = cast(list[object], item) if isinstance(item, list) else []
        if len(pair) != 2:
            raise _Invalid(f"{where}.{key}[{i}] must be [text, seconds]")
        name, seconds = pair
        if not isinstance(name, str) or isinstance(seconds, bool):
            raise _Invalid(f"{where}.{key}[{i}] must be [text, seconds]")
        if not isinstance(seconds, int | float):
            raise _Invalid(f"{where}.{key}[{i}] must be [text, seconds]")
        timed.append((name, float(seconds)))
    return tuple(timed)
