from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum
from pathlib import Path
from typing import Protocol

COMMAND_NAME = "computer-history"
ACTIVITYWATCH_BUNDLE_ID = "net.activitywatch.ActivityWatch"
OPEN_ACTIVITYWATCH = ("/usr/bin/open", "-g", "-b", ACTIVITYWATCH_BUNDLE_ID)
ALERT_REPEAT = timedelta(hours=1)


class HostError(Exception):
    """A call to macOS or the network failed."""


def check_keychain_names(service: str, account: str, doing: str) -> None:
    """Raise a HostError when a Keychain service or account name is empty or holds a quote,
    backslash or control character."""
    for name in (service, account):
        if not name or any(char in '"\\' or not char.isprintable() for char in name):
            raise HostError(
                f"could not {doing}: {name!r} is empty or holds a quote, backslash or control"
                " character"
            )


class JobBusy(HostError):
    """launchd is still busy with the job, as right after a boot-out."""


class AgentNotUnregistered(HostError):
    """The capture agent at the fixed path could not be unregistered and was left in place."""


class CheckOutcome(Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    CANCELLED = "cancelled"
    RUNNING = "running"


@dataclass(frozen=True)
class CheckRun:
    name: str
    outcome: CheckOutcome


@dataclass(frozen=True)
class GitState:
    branch: str | None
    clean: bool
    head: str
    origin_main: str | None


@dataclass(frozen=True)
class JobState:
    loaded: bool
    pid: int | None = None


class Notifier(Protocol):
    """Posts user notifications, the one part of the host a run that only notifies needs."""

    def notify(self, message: str) -> None:
        """Post a user notification under the app's one title."""
        ...


class Host(Notifier, Protocol):
    """Everything that touches macOS or the network."""

    def main_commits(self, limit: int) -> list[str]:
        """The newest commits on main, newest first."""
        ...

    def check_runs(self, commit: str) -> list[CheckRun]:
        """The latest run of each CI check on a commit."""
        ...

    def git_state(self, checkout: Path) -> GitState:
        """What git says about the checkout holding this folder, without fetching."""
        ...

    def build(self, commit: str, venv: Path) -> str:
        """Build the commit into a new virtual environment and return its frozen packages."""
        ...

    def agent_tree(self, commit: str) -> str:
        """The git tree hash of the capture agent's source folder at a commit."""
        ...

    def check_agent_toolchain(self) -> None:
        """Raise a HostError naming what the agent build lacks: Swift or the signing identity."""
        ...

    def build_agent(self, commit: str, app: Path) -> None:
        """Build and sign the capture agent from a fresh export of a commit, into the app path."""
        ...

    def install_agent(
        self, app: Path, fixed: Path, *, script_from: Path, request_screen_recording: bool
    ) -> datetime:
        """Replace the agent app at the fixed path with this one and register it, returning when it
        was registered."""
        ...

    def job(self, label: str) -> JobState: ...

    def load(self, plist: Path) -> None:
        """Load a LaunchAgent from its plist, raising JobBusy while launchd still boots out an
        earlier copy.
        """
        ...

    def unload(self, label: str) -> None:
        """Boot a loaded LaunchAgent out of the login session, stopping its process."""
        ...

    def activitywatch_running(self) -> bool: ...

    def open_activitywatch(self) -> None:
        """Open the ActivityWatch app in the background."""
        ...

    def keychain_password(self, service: str, account: str) -> str | None:
        """The generic password stored in the login Keychain under this service and account, or
        None when there is none."""
        ...

    def has_keychain_password(self, service: str, account: str) -> bool:
        """Whether the login Keychain holds a generic password under this service and account,
        found without reading the password."""
        ...

    def set_keychain_password(self, service: str, account: str, password: str) -> None:
        """Store a generic password in the login Keychain, replacing any stored before."""
        ...
