"""A host adapter for tests: records every call and plays back scripted answers."""

from __future__ import annotations

import plistlib
import shutil
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TypedDict

from spool_records import spool_line

import computer_history.store
from computer_history.cli import formatting as cli_formatting
from computer_history.host import (
    AgentNotUnregistered,
    CheckOutcome,
    CheckRun,
    GitState,
    HostError,
    JobBusy,
    JobState,
    check_keychain_names,
)
from computer_history.sources import HealthFile, StreakHealth
from computer_history.sources.capture_spool import RecordKind
from computer_history.stable import (
    BACKEND,
    PACKAGES_FILE_NAME,
    RELEASE_GATE,
)

FAKE_PYTHON = "python3.12"
AGENT_TREE = "e" * 40
AGENT_EXECUTABLE = Path("Contents") / "MacOS" / "ComputerHistoryAgent"
AGENT_INSTALL_SCRIPT = Path("Contents") / "Resources" / "install-app.sh"
MIGRATIONS = Path(computer_history.store.__file__).parent / "migrations"
OFFLINE = "could not list main's newest commits from GitHub: offline"
NOT_A_CHECKOUT = "could not read the checkout's HEAD: fatal: not a git repository"


def gate_runs(**outcomes: CheckOutcome | None) -> list[CheckRun]:
    named = {name: CheckOutcome.SUCCESS for name in RELEASE_GATE} | outcomes
    return [CheckRun(name, outcome) for name, outcome in named.items() if outcome is not None]


def installed_package(venv: Path) -> Path:
    return venv / "lib" / FAKE_PYTHON / "site-packages" / "computer_history"


def agent_built_from(app: Path) -> str | None:
    executable = app / AGENT_EXECUTABLE
    if not executable.is_file():
        return None
    return executable.read_text().removeprefix("agent built from ").strip()


def lay_out_agent(app: Path, commit: str) -> None:
    (app / AGENT_EXECUTABLE).parent.mkdir(parents=True)
    (app / AGENT_EXECUTABLE).write_text(f"agent built from {commit}\n")
    (app / AGENT_INSTALL_SCRIPT).parent.mkdir(parents=True)
    (app / AGENT_INSTALL_SCRIPT).write_text("#!/bin/sh\n")


BackendStart = Callable[["FakeHost"], None]


def completes_a_cycle(
    health: HealthFile, *, error: str | None = None, sources_unavailable: bool = False
) -> BackendStart:
    def start(_: FakeHost) -> None:
        now = datetime.now(UTC)
        if error is None:
            health.write(StreakHealth(now, last_success_at=now))
            return
        cycle = StreakHealth(now, 1, now, last_error=error, sources_unavailable=sources_unavailable)
        health.write(cycle)

    return start


def then(first: BackendStart, *later: BackendStart) -> BackendStart:
    """A backend that does first at start, then each later step at the next lookups of it."""

    def start(host: FakeHost) -> None:
        first(host)
        host.later.extend(later)

    return start


def crashes(host: FakeHost) -> None:
    """A backend whose process exits after launchd is first asked about it."""
    host.crashing = True


def stays_silent(_: FakeHost) -> None:
    """A backend that never completes a cycle, or an agent that runs but records nothing."""


AgentStart = Callable[["FakeHost"], None]


def write_record(spool: Path, kind: RecordKind, at: datetime) -> None:
    spool.mkdir(parents=True, exist_ok=True)
    with (spool / "open.part").open("a", encoding="utf-8") as file:
        file.write(spool_line(None, at, kind) + "\n")


def records(
    spool: Path, at: Callable[[], datetime], kind: RecordKind = RecordKind.CAPTURE
) -> AgentStart:
    def start(_: FakeHost) -> None:
        write_record(spool, kind, at())

    return start


def fails_to_register(error: str) -> AgentStart:
    """An agent whose app is put in place but that launchd never shows running."""

    def start(_: FakeHost) -> None:
        raise HostError(error)

    return start


class FakeHostOptions(TypedDict, total=False):
    """FakeHost's keyword arguments, for helpers that pass them through."""

    checks: Mapping[str, list[CheckRun]] | None
    loaded: Iterable[str]
    offline: bool
    git: GitState | None
    build_error: str | None
    build_blocks_packages: bool
    job_error: str | None
    unload_lingers: int
    busy_loads: int
    backend_starts: Iterable[BackendStart]
    activitywatch_running: bool
    opening_starts_activitywatch: bool
    notify_error: str | None
    agent_trees: Mapping[str, str] | None
    agent_tree_error: str | None
    agent_toolchain_missing: str | None
    agent_build_error: str | None
    agent_build_interrupted: bool
    agent_register_error: str | None
    agent_unregister_errors: Iterable[str | None]
    agent_starts: Iterable[AgentStart]
    keychain: Mapping[tuple[str, str], str] | None
    keychain_error: str | None


class FakeHost:
    """A scripted host adapter: commits, check runs, git state, builds, launchd jobs,
    notifications and Keychain entries. Booted-out jobs can linger loaded for a few lookups, and
    loads can fail busy.
    """

    def __init__(
        self,
        *,
        checks: Mapping[str, list[CheckRun]] | None = None,
        loaded: Iterable[str] = (),
        offline: bool = False,
        git: GitState | None = None,
        build_error: str | None = None,
        build_blocks_packages: bool = False,
        job_error: str | None = None,
        unload_lingers: int = 0,
        busy_loads: int = 0,
        backend_starts: Iterable[BackendStart] = (),
        activitywatch_running: bool = True,
        opening_starts_activitywatch: bool = True,
        notify_error: str | None = None,
        agent_trees: Mapping[str, str] | None = None,
        agent_tree_error: str | None = None,
        agent_toolchain_missing: str | None = None,
        agent_build_error: str | None = None,
        agent_build_interrupted: bool = False,
        agent_register_error: str | None = None,
        agent_unregister_errors: Iterable[str | None] = (),
        agent_starts: Iterable[AgentStart] = (),
        keychain: Mapping[tuple[str, str], str] | None = None,
        keychain_error: str | None = None,
    ) -> None:
        self.checks = dict(checks or {})
        self.jobs = {label: JobState(loaded=True, pid=100 + n) for n, label in enumerate(loaded)}
        self.offline = offline
        self.git = git
        self.off_main: dict[str, list[CheckRun]] = {}
        self.build_error = build_error
        self.build_blocks_packages = build_blocks_packages
        self.job_error = job_error
        self.unload_lingers = unload_lingers
        self.busy_loads = busy_loads
        self.lingering: dict[str, int] = {}
        self.backend_starts = list(backend_starts)
        self.crashing = False
        self.later: list[BackendStart] = []
        self.running_activitywatch = activitywatch_running
        self.opening_starts_activitywatch = opening_starts_activitywatch
        self.notify_error = notify_error
        self.notifications: list[str] = []
        self.agent_trees = dict(agent_trees or {})
        self.agent_tree_error = agent_tree_error
        self.agent_toolchain_missing = agent_toolchain_missing
        self.agent_build_error = agent_build_error
        self.agent_build_interrupted = agent_build_interrupted
        self.agent_register_error = agent_register_error
        self.agent_unregister_errors = list(agent_unregister_errors)
        self.agent_starts = list(agent_starts)
        self.screen_recording_requests: list[str] = []
        self.keychain = dict(keychain or {})
        self.keychain_error = keychain_error
        self.calls: list[tuple[str, str]] = []

    def main_commits(self, limit: int) -> list[str]:
        self.calls.append(("main_commits", str(limit)))
        if self.offline:
            raise HostError(OFFLINE)
        return list(self.checks)[:limit]

    def check_runs(self, commit: str) -> list[CheckRun]:
        self.calls.append(("check_runs", commit))
        if self.offline:
            raise HostError(OFFLINE)
        return (self.checks | self.off_main)[commit]

    def git_state(self, checkout: Path) -> GitState:
        self.calls.append(("git_state", str(checkout)))
        if self.git is None:
            raise HostError(NOT_A_CHECKOUT)
        return self.git

    def build(self, commit: str, venv: Path) -> str:
        self.calls.append(("build", commit))
        (venv / "bin").mkdir(parents=True)
        if self.build_error is not None:
            raise HostError(self.build_error)
        (venv / "bin" / "computer-history").write_text("#!/bin/sh\n")
        installed_package(venv).mkdir(parents=True)
        shutil.copytree(MIGRATIONS, installed_package(venv) / "store" / "migrations")
        if self.build_blocks_packages:
            (venv.parent / PACKAGES_FILE_NAME).mkdir()
        return f"computer-history @ git+https://example.invalid/repo@{commit}\n"

    def agent_tree(self, commit: str) -> str:
        self.calls.append(("agent_tree", commit))
        if self.agent_tree_error is not None:
            raise HostError(self.agent_tree_error)
        return self.agent_trees.get(commit, AGENT_TREE)

    def check_agent_toolchain(self) -> None:
        self.calls.append(("check_agent_toolchain", ""))
        if self.agent_toolchain_missing is not None:
            raise HostError(self.agent_toolchain_missing)

    def build_agent(self, commit: str, app: Path) -> None:
        self.calls.append(("build_agent", commit))
        if self.agent_build_error is not None:
            app.mkdir(parents=True)
            raise HostError(self.agent_build_error)
        lay_out_agent(app, commit)
        if self.agent_build_interrupted:
            raise KeyboardInterrupt

    def install_agent(
        self, app: Path, fixed: Path, *, script_from: Path, request_screen_recording: bool
    ) -> datetime:
        self.calls.append(("install_agent", str(app)))
        if not (script_from / AGENT_INSTALL_SCRIPT).is_file():
            raise HostError(f"{script_from} carries no {AGENT_INSTALL_SCRIPT}")
        unregister_error = (
            self.agent_unregister_errors.pop(0) if self.agent_unregister_errors else None
        )
        if unregister_error is not None:
            raise AgentNotUnregistered(unregister_error)
        if fixed.exists():
            shutil.rmtree(fixed)
        shutil.copytree(app, fixed, symlinks=True)
        registered_at = cli_formatting.utc_now()
        if self.agent_register_error is not None:
            raise HostError(self.agent_register_error)
        if self.agent_starts:
            self.agent_starts.pop(0)(self)
        if request_screen_recording:
            self.screen_recording_requests.append(str(fixed))
        return registered_at

    def job(self, label: str) -> JobState:
        self.calls.append(("job", label))
        if self.job_error is not None:
            raise HostError(self.job_error)
        if self.lingering.get(label, 0) > 0:
            self.lingering[label] -= 1
            return JobState(loaded=True)
        if label == BACKEND.label and self.later:
            self.later.pop(0)(self)
        state = self.jobs.get(label, JobState(loaded=False))
        if label == BACKEND.label and self.crashing and state.loaded:
            self.crashing = False
            self.jobs[label] = JobState(loaded=True)
        return state

    def load(self, plist: Path) -> None:
        label = str(plistlib.loads(plist.read_bytes())["Label"])
        self.calls.append(("load", label))
        if self.busy_loads > 0:
            self.busy_loads -= 1
            raise JobBusy(f"could not load {plist}: Bootstrap failed: 5: Input/output error")
        if self.lingering.get(label, 0) > 0:
            self.lingering[label] -= 1
            raise JobBusy(f"could not load {plist}: Bootstrap failed: 5: Input/output error")
        if label in self.jobs:
            raise HostError(f"{label} is already loaded")
        self.jobs[label] = JobState(loaded=True, pid=200 + len(self.calls))
        if label == BACKEND.label and self.backend_starts:
            self.backend_starts.pop(0)(self)

    def unload(self, label: str) -> None:
        self.calls.append(("unload", label))
        if self.jobs.pop(label, None) is None:
            raise HostError(f"{label} is not loaded")
        self.lingering[label] = self.unload_lingers

    def activitywatch_running(self) -> bool:
        self.calls.append(("activitywatch_running", ""))
        return self.running_activitywatch

    def open_activitywatch(self) -> None:
        self.calls.append(("open_activitywatch", ""))
        if self.opening_starts_activitywatch:
            self.running_activitywatch = True

    def notify(self, message: str) -> None:
        self.calls.append(("notify", message))
        if self.notify_error is not None:
            raise HostError(self.notify_error)
        self.notifications.append(message)

    def keychain_password(self, service: str, account: str) -> str | None:
        self.calls.append(("keychain_password", service))
        if self.keychain_error is not None:
            raise HostError(self.keychain_error)
        return self.keychain.get((service, account))

    def has_keychain_password(self, service: str, account: str) -> bool:
        self.calls.append(("has_keychain_password", service))
        if self.keychain_error is not None:
            raise HostError(self.keychain_error)
        return (service, account) in self.keychain

    def set_keychain_password(self, service: str, account: str, password: str) -> None:
        self.calls.append(("set_keychain_password", service))
        check_keychain_names(service, account, f'write the Keychain entry "{service}"')
        if self.keychain_error is not None:
            raise HostError(self.keychain_error)
        self.keychain[(service, account)] = password
