from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TypeVar, cast

from computer_history.host.contract import (
    COMMAND_NAME,
    OPEN_ACTIVITYWATCH,
    AgentNotUnregistered,
    CheckOutcome,
    CheckRun,
    GitState,
    HostError,
    JobBusy,
    JobState,
)
from computer_history.logs import fields

Answer = TypeVar("Answer")
log = logging.getLogger(__name__)
REPO = "thewisepup/open-computer-history"
GITHUB_API = f"https://api.github.com/repos/{REPO}"
REPO_GIT_URL = f"https://github.com/{REPO}"
GITHUB_TOKEN_ENV_VAR = "GITHUB_TOKEN"
GITHUB_TIMEOUT_SECONDS = 15
CHECK_RUNS_PAGE = 100
RATE_LIMITED_STATUSES = frozenset({403, 429})
PYTHON_VERSION = "3.12"
GIT_REF_MISSING = 1
ORIGIN_MAIN_REF = "refs/remotes/origin/main"
GIT_LOCATION_VARS = frozenset({"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"})
LAUNCHCTL = "/bin/launchctl"
LAUNCHCTL_BUSY_CODES = frozenset({5, 37})  # EIO, EALREADY: a boot-out still in progress
LAUNCHCTL_NO_SUCH_SERVICE = 113
COMMAND_TIMEOUT_SECONDS = 600
QUICK_COMMAND_TIMEOUT_SECONDS = 10
COMMIT_HASH = re.compile(r"[0-9a-f]{40}")
RUNNING_STATE = re.compile(r"^\s*state = running\s*$", re.MULTILINE)
PID_LINE = re.compile(r"^\s*pid = (\d+)\s*$", re.MULTILINE)
PGREP = "/usr/bin/pgrep"
PGREP_NONE_FOUND = 1
ACTIVITYWATCH_PROCESS = "aw-qt"
OSASCRIPT = "/usr/bin/osascript"
XCRUN = "/usr/bin/xcrun"
SECURITY = "/usr/bin/security"
KEYCHAIN_ITEM_MISSING = 44
KEYCHAIN_WRITE_TIMEOUT_SECONDS = 60
DITTO = "/usr/bin/ditto"
AGENT_SOURCE_FOLDER = "capture-agent"
AGENT_BUILD_SCRIPT = Path("scripts") / "build.sh"
AGENT_BUILT_APP = Path(".build") / "ComputerHistoryAgent.app"
SIGNING_IDENTITY = "Computer History Code Signing"
AGENT_BUILD_TIMEOUT_SECONDS = 1800
AGENT_INSTALL_SCRIPT = Path("Contents") / "Resources" / "install-app.sh"
AGENT_NOT_UNREGISTERED_EXIT = 3
NO_SCREEN_RECORDING_REQUEST = "--no-screen-recording-request"
REGISTERING_LINE = re.compile(r"^Registering at (\S+)$", re.MULTILINE)
NOTIFY_ENV_VAR = "COMPUTER_HISTORY_NOTIFY"
NOTIFICATION_TITLE = "Computer History"
NOTIFY_SCRIPT = (
    "on run argv",
    "display notification (item 2 of argv) with title (item 1 of argv)",
    "end run",
)


class LiveHost:
    def __init__(self, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        self._now = now

    def main_commits(self, limit: int) -> list[str]:
        doing = "list main's newest commits"
        commits = _github(f"/commits?sha=main&per_page={limit}", doing)
        return [_hash(commit.get("sha"), doing) for commit in cast(list[dict[str, Any]], commits)]

    def check_runs(self, commit: str) -> list[CheckRun]:
        found = _github(
            f"/commits/{commit}/check-runs?per_page={CHECK_RUNS_PAGE}",
            f"read the check runs of {commit}",
        )
        runs = cast(list[dict[str, Any]], cast(dict[str, Any], found)["check_runs"])
        return [CheckRun(str(run["name"]), _outcome(run)) for run in runs]

    def git_state(self, checkout: Path) -> GitState:
        found = shutil.which("git")
        if found is None:
            raise HostError("git is not installed (install it with `xcode-select --install`)")
        git = [found, "-C", str(checkout)]
        env = {key: value for key, value in os.environ.items() if key not in GIT_LOCATION_VARS}
        quick = QUICK_COMMAND_TIMEOUT_SECONDS
        head = _run(
            [*git, "rev-parse", "--verify", "HEAD"],
            "read the checkout's HEAD",
            timeout=quick,
            env=env,
        ).strip()
        branch = _ref(
            [*git, "symbolic-ref", "--quiet", "--short", "HEAD"],
            "read the checkout's branch",
            env=env,
        )
        status = _run(
            [*git, "status", "--porcelain"], "read the checkout's status", timeout=quick, env=env
        )
        origin_main = _ref(
            [*git, "rev-parse", "--verify", "--quiet", ORIGIN_MAIN_REF],
            "read the checkout's origin/main",
            env=env,
        )
        return GitState(branch, clean=not status.strip(), head=head, origin_main=origin_main)

    def build(self, commit: str, venv: Path) -> str:
        uv = shutil.which("uv")
        if uv is None:
            raise HostError("uv is not installed (install it with `brew install uv`)")
        python = str(venv / "bin" / "python")
        _run(
            [
                uv,
                "venv",
                "--python",
                PYTHON_VERSION,
                "--python-preference",
                "only-managed",
                str(venv),
            ],
            "create the virtual environment",
        )
        _run(
            [
                uv,
                "pip",
                "install",
                "--python",
                python,
                f"{COMMAND_NAME} @ git+{REPO_GIT_URL}@{commit}",
            ],
            f"install commit {commit}",
        )
        _run([str(venv / "bin" / COMMAND_NAME), "--help"], "run the built command")
        return _run([uv, "pip", "freeze", "--python", python], "list the installed packages")

    def agent_tree(self, commit: str) -> str:
        doing = f"read the capture agent's source tree at {commit}"
        listing = _github(f"/contents?ref={commit}", doing)
        if isinstance(listing, list):
            for entry in cast(list[dict[str, Any]], listing):
                if entry.get("name") == AGENT_SOURCE_FOLDER and entry.get("type") == "dir":
                    return _hash(entry.get("sha"), doing)
        raise HostError(f"could not {doing}: GitHub lists no {AGENT_SOURCE_FOLDER} folder there")

    def check_agent_toolchain(self) -> None:
        missing: list[str] = []
        found = _command(
            [XCRUN, "--find", "swift"], "look for Swift", timeout=QUICK_COMMAND_TIMEOUT_SECONDS
        )
        if found.returncode != 0:
            missing.append("Swift is not installed (run `xcode-select --install`)")
        identities = _run(
            [SECURITY, "find-identity", "-p", "codesigning"],
            "list the signing identities",
            timeout=QUICK_COMMAND_TIMEOUT_SECONDS,
        )
        if f'"{SIGNING_IDENTITY}"' not in identities:
            missing.append(
                f'the signing identity "{SIGNING_IDENTITY}" is not in your keychain (create a'
                " code-signing certificate of that name in Keychain Access)"
            )
        if missing:
            raise HostError("; ".join(missing))

    def build_agent(self, commit: str, app: Path) -> None:
        with tempfile.TemporaryDirectory(prefix=f"{COMMAND_NAME}-agent-") as scratch:
            source = _export(commit, Path(scratch)) / AGENT_SOURCE_FOLDER
            _run(
                ["/bin/sh", str(source / AGENT_BUILD_SCRIPT)],
                f"build and sign the capture agent at {commit}",
                timeout=AGENT_BUILD_TIMEOUT_SECONDS,
                env=os.environ | {"CODESIGN_IDENTITY": SIGNING_IDENTITY},
            )
            app.parent.mkdir(parents=True, exist_ok=True)
            _run([DITTO, str(source / AGENT_BUILT_APP), str(app)], "copy the built agent")

    def install_agent(
        self, app: Path, fixed: Path, *, script_from: Path, request_screen_recording: bool
    ) -> datetime:
        script = script_from / AGENT_INSTALL_SCRIPT
        if not script.is_file():
            raise HostError(
                f"{script_from} carries no {AGENT_INSTALL_SCRIPT}: it was built before the agent's"
                " app carried its install script, so update cannot install the agent with it"
            )
        flags = [] if request_screen_recording else [NO_SCREEN_RECORDING_REQUEST]
        doing = f"install the capture agent from {app} at {fixed}"
        done = _command(["/bin/sh", str(script), *flags, str(app), str(fixed)], doing)
        if done.returncode != 0:
            detail = (done.stderr or done.stdout).strip() or "no output"
            failure = f"could not {doing}: its install script exited {done.returncode}: {detail}"
            if done.returncode == AGENT_NOT_UNREGISTERED_EXIT:
                raise AgentNotUnregistered(failure)
            raise HostError(failure)
        for line in done.stderr.splitlines():
            log.warning("capture agent install script warned", extra=fields(line=line))
        return _registered_at(done.stdout) or self._now()

    def job(self, label: str) -> JobState:
        doing = f"ask launchd about {label}"
        shown = _command([LAUNCHCTL, "print", f"{_domain()}/{label}"], doing)
        if shown.returncode == LAUNCHCTL_NO_SUCH_SERVICE:
            return JobState(loaded=False)
        if shown.returncode != 0:
            raise HostError(_failure(doing, shown))
        pid = PID_LINE.search(shown.stdout) if RUNNING_STATE.search(shown.stdout) else None
        return JobState(loaded=True, pid=int(pid.group(1)) if pid else None)

    def load(self, plist: Path) -> None:
        doing = f"load {plist}"
        done = _command([LAUNCHCTL, "bootstrap", _domain(), str(plist)], doing)
        if done.returncode in LAUNCHCTL_BUSY_CODES:
            raise JobBusy(_failure(doing, done))
        if done.returncode != 0:
            raise HostError(_failure(doing, done))

    def unload(self, label: str) -> None:
        _run([LAUNCHCTL, "bootout", f"{_domain()}/{label}"], f"boot out {label}")

    def activitywatch_running(self) -> bool:
        doing = "look for ActivityWatch's process"
        found = _command(
            [PGREP, "-x", "-U", str(os.getuid()), ACTIVITYWATCH_PROCESS],
            doing,
            timeout=QUICK_COMMAND_TIMEOUT_SECONDS,
        )
        if found.returncode not in (0, PGREP_NONE_FOUND):
            raise HostError(_failure(doing, found))
        return found.returncode == 0

    def open_activitywatch(self) -> None:
        _run(list(OPEN_ACTIVITYWATCH), "open ActivityWatch", timeout=QUICK_COMMAND_TIMEOUT_SECONDS)

    def notify(self, message: str) -> None:
        if os.environ.get(NOTIFY_ENV_VAR) == "0":
            return
        script = [arg for line in NOTIFY_SCRIPT for arg in ("-e", line)]
        _run(
            [OSASCRIPT, *script, NOTIFICATION_TITLE, message],
            "post a notification",
            timeout=QUICK_COMMAND_TIMEOUT_SECONDS,
        )

    def keychain_password(self, service: str, account: str) -> str | None:
        found = self._find_keychain_entry(service, account, "-w")
        return None if found is None else found.removesuffix("\n")

    def has_keychain_password(self, service: str, account: str) -> bool:
        return self._find_keychain_entry(service, account) is not None

    def _find_keychain_entry(self, service: str, account: str, *flags: str) -> str | None:
        doing = f'read the Keychain entry "{service}"'
        found = _command(
            [SECURITY, "find-generic-password", "-s", service, "-a", account, *flags],
            doing,
            timeout=QUICK_COMMAND_TIMEOUT_SECONDS,
        )
        if found.returncode == KEYCHAIN_ITEM_MISSING:
            return None
        if found.returncode != 0:
            raise HostError(_keychain_failure(doing, found))
        return found.stdout

    def set_keychain_password(self, service: str, account: str, password: str) -> None:
        doing = f'write the Keychain entry "{service}"'
        for name in (service, account):
            if not name or any(char in '"\\' or not char.isprintable() for char in name):
                raise HostError(
                    f"could not {doing}: {name!r} is empty or holds a quote, backslash or"
                    " control character"
                )
        data = password.encode().hex()
        line = f'add-generic-password -U -s "{service}" -a "{account}" -X {data}\n'
        done = _command([SECURITY, "-i"], doing, timeout=KEYCHAIN_WRITE_TIMEOUT_SECONDS, stdin=line)
        if done.returncode != 0:
            raise HostError(_keychain_failure(doing, done, password, data))


def _hash(answer: object, doing: str) -> str:
    if isinstance(answer, str) and COMMIT_HASH.fullmatch(answer):
        return answer
    raise HostError(f"could not {doing} from GitHub: it answered {answer!r:.60} for a hash")


def _export(commit: str, scratch: Path) -> Path:
    tarball = scratch / "source.tar.gz"
    _github_download(f"/tarball/{commit}", tarball, f"download commit {commit}")
    unpacked = scratch / "source"
    try:
        with tarfile.open(tarball) as archive:
            archive.extractall(unpacked, filter="data")
    except (OSError, tarfile.TarError) as exc:
        raise HostError(f"could not unpack commit {commit}: {exc}") from exc
    tops = list(unpacked.iterdir())
    if len(tops) != 1:
        raise HostError(f"could not unpack commit {commit}: {len(tops)} top folders")
    return tops[0]


def _registered_at(output: str) -> datetime | None:
    """When the install script registered the agent."""
    found = REGISTERING_LINE.search(output)
    try:
        return datetime.fromisoformat(found.group(1)) if found else None
    except ValueError:
        return None


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _outcome(run: dict[str, Any]) -> CheckOutcome:
    if run.get("status") != "completed":
        return CheckOutcome.RUNNING
    match run.get("conclusion"):
        case "success":
            return CheckOutcome.SUCCESS
        case "cancelled":
            return CheckOutcome.CANCELLED
        case _:
            return CheckOutcome.FAILURE


def _github(path: str, doing: str) -> object:
    return _from_github(path, doing, json.load)


def _github_download(path: str, target: Path, doing: str) -> None:
    def save(response: Any) -> None:
        with target.open("wb") as saved:
            shutil.copyfileobj(response, saved)

    _from_github(path, doing, save)


def _from_github(path: str, doing: str, read: Callable[[Any], Answer]) -> Answer:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": COMMAND_NAME}
    token = os.environ.get(GITHUB_TOKEN_ENV_VAR)
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(GITHUB_API + path, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=GITHUB_TIMEOUT_SECONDS) as response:
            return read(response)
    except urllib.error.HTTPError as exc:
        raise HostError(f"could not {doing} from GitHub: {_refusal(exc, bool(token))}") from exc
    except (OSError, ValueError) as exc:
        raise HostError(f"could not {doing} from GitHub: {exc}") from exc


def _refusal(exc: urllib.error.HTTPError, authenticated: bool) -> str:
    if exc.code not in RATE_LIMITED_STATUSES or exc.headers.get("X-RateLimit-Remaining") != "0":
        return f"GitHub answered {exc.code} {exc.reason}"
    reset = str(exc.headers.get("X-RateLimit-Reset", ""))
    at = datetime.fromtimestamp(int(reset)).strftime("%H:%M") if reset.isdigit() else "soon"
    if authenticated:
        return f"GitHub's rate limit for $GITHUB_TOKEN is used up; it resets at {at}"
    return (
        "GitHub's unauthenticated rate limit (60 requests an hour) is used up; it resets at"
        f" {at}, or set ${GITHUB_TOKEN_ENV_VAR} to raise it"
    )


def _command(
    command: list[str],
    doing: str,
    *,
    timeout: float = COMMAND_TIMEOUT_SECONDS,
    env: dict[str, str] | None = None,
    stdin: str | None = None,
) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, env=env, input=stdin
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HostError(f"could not {doing}: {exc}") from exc


def _failure(doing: str, done: subprocess.CompletedProcess[str]) -> str:
    detail = (done.stderr or done.stdout).strip().splitlines()
    return f"could not {doing}: {detail[-1] if detail else f'exit code {done.returncode}'}"


def _keychain_failure(doing: str, done: subprocess.CompletedProcess[str], *secrets: str) -> str:
    """Why security failed, from its last line of stderr only, with the secret cut out."""
    lines = done.stderr.strip().splitlines()
    detail = lines[-1] if lines else f"exit code {done.returncode}"
    for secret in filter(None, secrets):
        detail = detail.replace(secret, "[secret]")
    return f"could not {doing}: {detail}"


def _ref(command: list[str], doing: str, *, env: dict[str, str] | None = None) -> str | None:
    done = _command(command, doing, timeout=QUICK_COMMAND_TIMEOUT_SECONDS, env=env)
    if done.returncode == GIT_REF_MISSING:
        return None
    if done.returncode != 0:
        raise HostError(_failure(doing, done))
    return done.stdout.strip()


def _run(
    command: list[str],
    doing: str,
    *,
    timeout: float = COMMAND_TIMEOUT_SECONDS,
    env: dict[str, str] | None = None,
) -> str:
    done = _command(command, doing, timeout=timeout, env=env)
    if done.returncode != 0:
        raise HostError(_failure(doing, done))
    return done.stdout
