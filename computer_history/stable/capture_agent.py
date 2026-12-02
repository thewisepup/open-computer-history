from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from datetime import datetime
from enum import Enum, auto
from pathlib import Path
from typing import assert_never

from computer_history.host import Host
from computer_history.stable.layout import Layout
from computer_history.stable.versions import (
    InstalledVersion,
    carried_agent,
    stepped,
    version_state,
)
from computer_history.store import replace_atomically, swap_directory


class AgentRecord(Enum):
    NONE = auto()
    UNKNOWN = auto()
    MATCHING = auto()
    STALE = auto()


@dataclass(frozen=True)
class InstalledAgent:
    built_from: str
    installed_at: datetime


@dataclass(frozen=True)
class UnreadableAgentRecord:
    """The installed agent's record could not be read, and why."""

    error: str


@dataclass(frozen=True)
class AgentPlan:
    """The commit the new version's agent app comes from, and the app to copy if unchanged."""

    built_from: str
    copy_from: Path | None = None
    unreadable_record: str | None = None

    @property
    def changed(self) -> bool:
        return self.copy_from is None


def installed_agent(layout: Layout) -> InstalledAgent | UnreadableAgentRecord | None:
    if not layout.capture_agent_app.is_dir():
        return None
    return _read_record(layout)


def agent_record(
    host: Host, layout: Layout, commit: str
) -> tuple[AgentRecord, InstalledAgent | UnreadableAgentRecord | None]:
    """The installed agent's record, and whether its agent source matches a commit's."""
    if not layout.capture_agent_app.is_dir():
        return AgentRecord.NONE, None
    installed = _read_record(layout)
    if not isinstance(installed, InstalledAgent):
        return AgentRecord.UNKNOWN, installed
    built_from = installed.built_from
    if built_from == commit or host.agent_tree(commit) == host.agent_tree(built_from):
        return AgentRecord.MATCHING, installed
    return AgentRecord.STALE, installed


def _read_record(layout: Layout) -> InstalledAgent | UnreadableAgentRecord | None:
    try:
        raw = layout.installed_agent.read_bytes()
    except FileNotFoundError:
        return None
    except OSError as exc:
        return UnreadableAgentRecord(f"{layout.installed_agent} could not be read ({exc})")
    try:
        data = json.loads(raw.decode("utf-8"))
        return InstalledAgent(
            str(data["built_from"]), datetime.fromisoformat(str(data["installed_at"]))
        )
    except (ValueError, KeyError, TypeError, RecursionError) as exc:
        return UnreadableAgentRecord(f"{layout.installed_agent} is corrupt ({exc!r})")


def record_installed_agent(layout: Layout, built_from: str, installed_at: datetime) -> None:
    line = json.dumps({"built_from": built_from, "installed_at": installed_at.isoformat()})
    replace_atomically(
        layout.installed_agent, lambda staged: staged.write_text(f"{line}\n", encoding="utf-8")
    )


def record_installed_agent_or_note(
    layout: Layout, built_from: str, installed_at: datetime, problems: list[str]
) -> None:
    try:
        record_installed_agent(layout, built_from, installed_at)
    except OSError as exc:
        problems.append(f"the installed agent's record could not be written: {exc}")


def plan_agent(host: Host, layout: Layout, commit: str, old: InstalledVersion) -> AgentPlan:
    """Build the agent when its source changed or the installed one is unknown, else copy the
    installed app.
    """
    record, installed = agent_record(host, layout, commit)
    match record:
        case AgentRecord.NONE | AgentRecord.STALE:
            return AgentPlan(commit)
        case AgentRecord.UNKNOWN:
            if isinstance(installed, UnreadableAgentRecord):
                return AgentPlan(commit, unreadable_record=installed.error)
            return AgentPlan(commit)
        case AgentRecord.MATCHING:
            assert isinstance(installed, InstalledAgent), "a matching record was read"
            built_from = installed.built_from
            old_folder = layout.versions / old.name
            if carried_agent(layout, old_folder) == built_from:
                return AgentPlan(built_from, layout.agent_app(old_folder))
            return AgentPlan(built_from, layout.capture_agent_app)
        case _:
            assert_never(record)


def place_agent(host: Host, layout: Layout, plan: AgentPlan, version: Path) -> None:
    app, note = layout.agent_app(version), layout.agent_commit(version)
    before = version_state(layout, version)
    try:
        if plan.copy_from is None:
            host.build_agent(plan.built_from, app)
        else:
            shutil.copytree(plan.copy_from, app, symlinks=True)
        note.write_text(f"{plan.built_from}\n", encoding="utf-8")
        stepped(layout, version, before)
    except BaseException:
        shutil.rmtree(app, ignore_errors=True)
        note.unlink(missing_ok=True)
        raise


def keep_installed_app(layout: Layout, version: Path) -> None:
    installed = installed_agent(layout)
    built_from = installed.built_from if isinstance(installed, InstalledAgent) else None
    if built_from is not None and carried_agent(layout, version) == built_from:
        return
    if not layout.capture_agent_app.is_dir():
        return
    app, note = layout.agent_app(version), layout.agent_commit(version)
    before = version_state(layout, version)
    staged = _staged_copy(layout.capture_agent_app, app)
    note.unlink(missing_ok=True)
    swap_directory(staged, app)
    if built_from is not None:
        note.write_text(f"{built_from}\n", encoding="utf-8")
    stepped(layout, version, before)


def set_aside_fallen_back(layout: Layout, version: Path, restored: Path) -> Path:
    app, note = layout.agent_app(version), layout.agent_commit(version)
    kept, kept_note = layout.fell_back_agent_app(version), layout.fell_back_agent_commit(version)
    before = version_state(layout, version)
    staged = _staged_copy(layout.agent_app(restored), app)
    fell_back_from = carried_agent(layout, version)
    note.unlink(missing_ok=True)
    swap_directory(staged, app, keep=kept)
    built_from = carried_agent(layout, restored)
    if built_from is not None:
        note.write_text(f"{built_from}\n", encoding="utf-8")
    if not kept.is_dir():
        kept_note.unlink(missing_ok=True)
        raise FileNotFoundError(f"{kept} is missing after the swap")
    if fell_back_from is None:
        kept_note.unlink(missing_ok=True)
    else:
        line = f"{fell_back_from}\n"
        replace_atomically(kept_note, lambda path: path.write_text(line, encoding="utf-8"))
    stepped(layout, version, before)
    return kept


def _staged_copy(source: Path, app: Path) -> Path:
    staged = app.with_name(f".{app.name}.staged")
    shutil.rmtree(staged, ignore_errors=True)
    try:
        shutil.copytree(source, staged, symlinks=True)
    except BaseException:
        shutil.rmtree(staged, ignore_errors=True)
        raise
    return staged
