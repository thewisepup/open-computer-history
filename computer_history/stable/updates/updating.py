from __future__ import annotations

import shutil
import signal
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from types import FrameType
from typing import assert_never

from computer_history.host import Host, HostError
from computer_history.stable.gate import GateVerdict, newest_passing, none_passed
from computer_history.stable.launch_agents import BACKEND
from computer_history.stable.layout import NOTHING_CHANGED, Layout
from computer_history.stable.update_log import (
    AgentOutcome,
    UpdateAction,
    UpdateLogEntry,
    append_or_note,
)
from computer_history.stable.updates.agent_waiting import (
    ActiveBetween,
    AgentCheck,
    NewestAgentRecord,
    wait_for_agent_record,
)
from computer_history.stable.updates.falling_back import fall_back
from computer_history.stable.updates.phases import UpdatePhase
from computer_history.stable.updates.preparing import Prepared, UpdateFailed, prepare
from computer_history.stable.updates.swapping import (
    AgentSwap,
    SwapEnd,
    fall_back_agent,
    swap_agent,
)
from computer_history.stable.updates.waiting import (
    FIRST_CYCLE_WAIT_SECONDS,
    LastCycle,
    wait_for_first_cycle,
)
from computer_history.stable.versions import InstalledVersion, point, pointed, version_name
from computer_history.store import DatabaseCopy

INTERRUPTED = "the update was interrupted before the backend's first ingest cycle"
AGENT_INTERRUPTED = (
    "the update was interrupted while waiting for the new capture agent's first record"
)
INTERRUPTING_SIGNALS = (signal.SIGINT, signal.SIGTERM)


@dataclass(frozen=True)
class UpdateReport:
    """What update did (action None when already up to date) and what became of the capture
    agent.
    """

    action: UpdateAction | None
    commit: str
    kept: str
    skipped: tuple[GateVerdict, ...] = ()
    behind: bool = False
    backup: DatabaseCopy | None = None
    reason: str | None = None
    restored: Path | None = None
    removed: Path | None = None
    interrupted: bool = False
    problems: tuple[str, ...] = ()
    agent: AgentCheck | None = None

    @property
    def version(self) -> str:
        return version_name(self.commit)


@dataclass(frozen=True)
class UpdateRun:
    host: Host
    layout: Layout
    commit: str
    skipped: tuple[GateVerdict, ...]
    prepared: Prepared
    now: Callable[[], datetime]
    sleep: Callable[[float], None]
    monotonic: Callable[[], float]


@dataclass(frozen=True)
class FirstCycle:
    problem: str | None
    interrupted: bool = False


def update(
    host: Host,
    layout: Layout,
    *,
    last_cycle: LastCycle,
    newest_record: NewestAgentRecord,
    active_between: ActiveBetween,
    now: Callable[[], datetime],
    wait_seconds: float = FIRST_CYCLE_WAIT_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> UpdateReport:
    """Move current to the newest main commit the release gate passes, then swap in a changed
    capture agent and wait for its first record, falling back on its own.
    """
    old = pointed(layout.current)
    if old is None:
        raise UpdateFailed(f"there is no stable install in {layout.live}; run install first")
    try:
        search = newest_passing(host)
    except HostError as exc:
        raise UpdateFailed(f"{exc} ({NOTHING_CHANGED})") from exc
    if search.chosen is None:
        raise UpdateFailed(f"{none_passed(search.skipped)} ({NOTHING_CHANGED})")
    commit = search.chosen.commit
    behind = any(version_name(verdict.commit) == old.name for verdict in search.skipped)
    if behind or version_name(commit) == old.name:
        return UpdateReport(None, commit, old.name, search.skipped, behind=behind)
    with _signals_interrupt():
        prepared = prepare(host, layout, commit, old, now=now, sleep=sleep)
        run = UpdateRun(host, layout, commit, search.skipped, prepared, now, sleep, monotonic)
        first = _switch(run, last_cycle, wait_seconds)
    agent_notes = _unreadable_agent_note(prepared)
    if first.problem is not None:
        with _signals_deferred() as deferred:
            report = _fell_back(run, first.problem, first.interrupted)
        report = replace(report, problems=(*agent_notes, *report.problems))
        return replace(report, interrupted=True) if deferred else report
    prepared.phases.advance(UpdatePhase.FIRST_CYCLE_OK)
    with _signals_deferred() as deferred:
        problems = agent_notes + _release_hold(prepared)
        swap = swap_agent(host, layout, prepared) if prepared.agent.changed else None
    interrupted = bool(deferred)
    if swap is None:
        check = AgentCheck(AgentOutcome.UNCHANGED, "its source is the same")
    else:
        check, interrupted = _agent_check(run, swap, interrupted, newest_record, active_between)
    with _signals_deferred() as deferred:
        report = _finish(run, check, swap)
    problems.extend(report.problems)
    return replace(report, interrupted=interrupted or bool(deferred), problems=tuple(problems))


def _fell_back(run: UpdateRun, problem: str, interrupted: bool) -> UpdateReport:
    prepared = run.prepared
    fell_back = fall_back(run.host, run.layout, prepared, problem, now=run.now, sleep=run.sleep)
    return UpdateReport(
        UpdateAction.FELL_BACK,
        run.commit,
        prepared.old.name,
        run.skipped,
        backup=prepared.backup,
        reason=problem,
        restored=fell_back.restored,
        interrupted=interrupted,
        problems=fell_back.problems,
    )


def _unreadable_agent_note(prepared: Prepared) -> list[str]:
    unreadable = prepared.agent.unreadable_record
    if unreadable is None:
        return []
    return [f"{unreadable}, so the capture agent's source was taken as changed"]


def _release_hold(prepared: Prepared) -> list[str]:
    try:
        prepared.hold.release()
    except OSError as exc:
        return [f"the spool hold {prepared.hold.path} could not be removed: {exc}"]
    return []


def _agent_check(
    run: UpdateRun,
    swap: AgentSwap,
    interrupted: bool,
    newest_record: NewestAgentRecord,
    active_between: ActiveBetween,
) -> tuple[AgentCheck, bool]:
    match swap.end:
        case SwapEnd.LEFT_RUNNING:
            kept = f"{run.prepared.old.name}'s capture agent keeps running"
            return AgentCheck(AgentOutcome.NOT_SWAPPED, kept), interrupted
        case SwapEnd.FAILED:
            failure = swap.failure or AGENT_INTERRUPTED
            return AgentCheck(AgentOutcome.FELL_BACK, failure), interrupted
        case SwapEnd.STARTED:
            assert swap.at is not None, "a started swap has its registration time"
            run.prepared.phases.advance(UpdatePhase.AGENT_SWAPPED)
            if interrupted:
                return AgentCheck(AgentOutcome.FELL_BACK, AGENT_INTERRUPTED), True
            check, interrupted = _check_agent(run, swap.at, newest_record, active_between)
            if check.outcome is AgentOutcome.VERIFIED:
                run.prepared.phases.advance(UpdatePhase.AGENT_VERIFIED)
            return check, interrupted
        case _:
            assert_never(swap.end)


def _check_agent(
    run: UpdateRun,
    swapped_at: datetime,
    newest_record: NewestAgentRecord,
    active_between: ActiveBetween,
) -> tuple[AgentCheck, bool]:
    try:
        with _signals_interrupt():
            check = wait_for_agent_record(
                newest_record,
                active_between,
                swapped_at,
                now=run.now,
                sleep=run.sleep,
                monotonic=run.monotonic,
            )
    except KeyboardInterrupt:
        return AgentCheck(AgentOutcome.FELL_BACK, AGENT_INTERRUPTED), True
    return check, False


def _finish(run: UpdateRun, check: AgentCheck, swap: AgentSwap | None) -> UpdateReport:
    layout, prepared = run.layout, run.prepared
    old = prepared.old
    problems = [] if swap is None else list(swap.problems)
    if check.outcome is AgentOutcome.FELL_BACK:
        fell_back = fall_back_agent(
            run.host, layout, prepared, check.detail or AGENT_INTERRUPTED, now=run.now
        )
        problems += fell_back.problems
        check = replace(check, kept=fell_back.kept)
    removed = _remove_version(layout, prepared.old_previous, keep=(prepared.new, old.name))
    entry = UpdateLogEntry(
        run.now(), UpdateAction.UPDATED, old.name, prepared.new, agent=check.outcome
    )
    append_or_note(layout.update_log, entry, problems)
    prepared.phases.advance(UpdatePhase.FINISHED)
    return UpdateReport(
        UpdateAction.UPDATED,
        run.commit,
        old.name,
        run.skipped,
        backup=prepared.backup,
        removed=removed,
        problems=tuple(problems),
        agent=check,
    )


def _switch(run: UpdateRun, last_cycle: LastCycle, wait_seconds: float) -> FirstCycle:
    layout, prepared = run.layout, run.prepared
    try:
        try:
            point(layout.previous, prepared.old.name)
            prepared.phases.advance(UpdatePhase.PREVIOUS_FLIPPED)
            point(layout.current, prepared.new)
            prepared.phases.advance(UpdatePhase.CURRENT_FLIPPED)
            started_at = run.now()
            prepared.stopped.load(BACKEND)
            prepared.phases.advance(UpdatePhase.BACKEND_LOADED)
        except (HostError, OSError) as exc:
            return FirstCycle(f"the backend could not be started on the new version: {exc}")
        problem = wait_for_first_cycle(
            run.host, last_cycle, started_at, wait_seconds=wait_seconds, monotonic=run.monotonic
        )
    except KeyboardInterrupt:
        return FirstCycle(INTERRUPTED, interrupted=True)
    return FirstCycle(problem)


def _remove_version(
    layout: Layout, version: InstalledVersion | None, *, keep: tuple[str, ...]
) -> Path | None:
    if version is None or version.name in keep:
        return None
    folder = layout.versions / version.name
    shutil.rmtree(folder, ignore_errors=True)
    return folder


@contextmanager
def _signals_interrupt() -> Generator[None]:
    def interrupt(signum: int, frame: FrameType | None) -> None:
        raise KeyboardInterrupt

    with _handling(interrupt):
        yield


@contextmanager
def _signals_deferred() -> Generator[list[int]]:
    """Ctrl-C and SIGTERM are only noted while a fallback or the update's last steps run."""
    received: list[int] = []

    def note(signum: int, frame: FrameType | None) -> None:
        received.append(signum)

    with _handling(note):
        yield received


@contextmanager
def _handling(handler: Callable[[int, FrameType | None], None]) -> Generator[None]:
    try:
        previous = [(signum, signal.signal(signum, handler)) for signum in INTERRUPTING_SIGNALS]
    except ValueError:
        yield
        return
    try:
        yield
    finally:
        for signum, before in previous:
            signal.signal(signum, before)
