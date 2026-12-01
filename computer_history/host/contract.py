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
    """A call to macOS or the network failed; the message says which and why."""


class JobBusy(HostError):
    """launchd is still busy with the job, as right after a boot-out; trying again may work."""


class AgentNotUnregistered(HostError):
    """The capture agent at the fixed path could not be unregistered, so it was left as it was."""


class CheckOutcome(Enum):
    SUCCESS = "success"
    FAILURE = "failure"
    CANCELLED = "cancelled"
    RUNNING = "running"


@dataclass(frozen=True)
class CheckRun:
    """One CI check's latest run on a commit."""

    name: str
    outcome: CheckOutcome


@dataclass(frozen=True)
class GitState:
    """What git says about a checkout: its branch, whether it is clean, HEAD and origin/main."""

    branch: str | None
    clean: bool
    head: str
    origin_main: str | None


@dataclass(frozen=True)
class JobState:
    """What launchd says about a LaunchAgent: whether it is loaded, and its process if running."""

    loaded: bool
    pid: int | None = None


class Host(Protocol):
    """Everything that touches macOS or the network: launchctl, GitHub, git, uv, Swift and
    codesign, ActivityWatch's app and user notifications."""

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

    def install_agent(self, app: Path, fixed: Path, *, request_screen_recording: bool) -> datetime:
        """Put an app over the agent's fixed path through the app's own install script: unregister
        the old one (AgentNotUnregistered when it could not be, before anything changed), replace
        it, register and retry until launchd shows it running, then ask for Screen Recording when
        requested; returns when it was first registered, after the old one was unregistered."""
        ...

    def job(self, label: str) -> JobState:
        """The state of the LaunchAgent with this label in the login session."""
        ...

    def load(self, plist: Path) -> None:
        """Load a LaunchAgent from its plist into the login session.

        Raises JobBusy while launchd is still booting out an earlier copy.
        """
        ...

    def unload(self, label: str) -> None:
        """Boot a loaded LaunchAgent out of the login session, stopping its process."""
        ...

    def activitywatch_running(self) -> bool:
        """Whether the ActivityWatch app is running in this user's session."""
        ...

    def open_activitywatch(self) -> None:
        """Open the ActivityWatch app in the background."""
        ...

    def notify(self, message: str) -> None:
        """Post a user notification under the app's one title."""
        ...
