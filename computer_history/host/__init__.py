"""The host adapter: the one seam to macOS and the network.

    contract.py   Host (the Protocol) and Notifier (its notify alone), its
                  answers (CheckRun, GitState, JobState), HostError,
                  check_keychain_names (a Keychain name the security
                  line can carry),
                  JobBusy (launchd not done with a job yet) and
                  AgentNotUnregistered (the agent at the fixed path left as it
                  was), the command
                  that opens ActivityWatch, and how often a lasting problem may
                  notify again
        |
    live.py       LiveHost: launchctl in the login session, GitHub's public API
                  for check runs on main and the agent's source tree, git for a
                  checkout's state, uv for building a stable version, the agent's
                  toolchain check, build from a fresh export and install over its
                  fixed path through the newest app's install-app.sh, pgrep and
                  open for ActivityWatch, osascript for notifications under the
                  one title, off when $COMPUTER_HISTORY_NOTIFY is 0, security for
                  generic passwords in the login Keychain (written through its
                  stdin, never its arguments)

Commands build a LiveHost and pass it down; tests pass a fake that records calls.
"""

from computer_history.host.contract import (
    ALERT_REPEAT,
    COMMAND_NAME,
    OPEN_ACTIVITYWATCH,
    AgentNotUnregistered,
    CheckOutcome,
    CheckRun,
    GitState,
    Host,
    HostError,
    JobBusy,
    JobState,
    Notifier,
    check_keychain_names,
)
from computer_history.host.live import GIT_LOCATION_VARS, NOTIFY_ENV_VAR, LiveHost

__all__ = [
    "ALERT_REPEAT",
    "COMMAND_NAME",
    "GIT_LOCATION_VARS",
    "NOTIFY_ENV_VAR",
    "OPEN_ACTIVITYWATCH",
    "AgentNotUnregistered",
    "CheckOutcome",
    "CheckRun",
    "GitState",
    "Host",
    "HostError",
    "JobBusy",
    "JobState",
    "LiveHost",
    "Notifier",
    "check_keychain_names",
]
