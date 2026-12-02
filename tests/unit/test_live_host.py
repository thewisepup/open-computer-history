from __future__ import annotations

import io
import json
import logging
import os
import plistlib
import subprocess
import tarfile
import urllib.error
import urllib.request
from datetime import UTC, datetime
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from computer_history.host import (
    OPEN_ACTIVITYWATCH,
    AgentNotUnregistered,
    CheckOutcome,
    CheckRun,
    GitState,
    HostError,
    JobBusy,
    JobState,
    LiveHost,
    live,
)
from computer_history.stable import BACKEND

LAUNCHCTL_RUNNING = f"""gui/501/{BACKEND.label} = {{
\tactive count = 1
\tpath = /Users/someone/Library/LaunchAgents/{BACKEND.label}.plist
\ttype = LaunchAgent
\tstate = running

\tprogram = /Users/someone/.local/bin/computer-history
\tpid = 4242
\tlast exit code = (never exited)
}}
"""
LAUNCHCTL_WAITING = LAUNCHCTL_RUNNING.replace("state = running", "state = not running").replace(
    "\tpid = 4242\n", ""
)
UV = "/opt/homebrew/bin/uv"
GIT = "/usr/bin/git"
HEAD = "c" * 40
ORIGIN_MAIN = "d" * 40


@pytest.fixture(autouse=True)
def no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(live.GITHUB_TOKEN_ENV_VAR, raising=False)


@pytest.fixture(autouse=True)
def notifications_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(live.NOTIFY_ENV_VAR, raising=False)


def github_answers(monkeypatch: pytest.MonkeyPatch, answer: object) -> list[urllib.request.Request]:
    asked: list[urllib.request.Request] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        asked.append(request)
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(json.dumps(answer).encode())

    monkeypatch.setattr(live.urllib.request, "urlopen", urlopen)
    return asked


def rate_limited(status: int, remaining: str) -> urllib.error.HTTPError:
    headers = Message()
    headers["X-RateLimit-Remaining"] = remaining
    headers["X-RateLimit-Reset"] = "1795000000"
    return urllib.error.HTTPError(live.GITHUB_API, status, "rate limit exceeded", headers, None)


def commands_answer(
    monkeypatch: pytest.MonkeyPatch, returncode: int = 0, stdout: str = "", stderr: str = ""
) -> list[list[str]]:
    ran: list[list[str]] = []

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        ran.append(command)
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    monkeypatch.setattr(live.subprocess, "run", run)
    return ran


def commands_answer_each(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, tuple[int, str, str]]
) -> list[list[str]]:
    ran: list[list[str]] = []

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        ran.append(command)
        code, stdout, stderr = answers.get(command[0], (0, "", ""))
        return subprocess.CompletedProcess(command, code, stdout, stderr)

    monkeypatch.setattr(live.subprocess, "run", run)
    return ran


def test_check_runs_read_running_failed_and_cancelled_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = [
        {"name": "unit", "status": "completed", "conclusion": "success"},
        {"name": "data", "status": "in_progress", "conclusion": None},
        {"name": "poc", "status": "queued", "conclusion": None},
        {"name": "lint", "status": "completed", "conclusion": "failure"},
        {"name": "secrets", "status": "completed", "conclusion": "cancelled"},
        {"name": "perf", "status": "completed", "conclusion": "timed_out"},
        {"name": "typecheck", "status": "completed", "conclusion": "skipped"},
    ]
    asked = github_answers(monkeypatch, {"total_count": len(runs), "check_runs": runs})

    found = LiveHost().check_runs("abc123")

    assert found == [
        CheckRun("unit", CheckOutcome.SUCCESS),
        CheckRun("data", CheckOutcome.RUNNING),
        CheckRun("poc", CheckOutcome.RUNNING),
        CheckRun("lint", CheckOutcome.FAILURE),
        CheckRun("secrets", CheckOutcome.CANCELLED),
        CheckRun("perf", CheckOutcome.FAILURE),
        CheckRun("typecheck", CheckOutcome.FAILURE),
    ]
    assert [request.full_url for request in asked] == [
        f"{live.GITHUB_API}/commits/abc123/check-runs?per_page={live.CHECK_RUNS_PAGE}"
    ]


def test_main_commits_are_read_newest_first(monkeypatch: pytest.MonkeyPatch) -> None:
    asked = github_answers(monkeypatch, [{"sha": "c" * 40}, {"sha": "b" * 40}])

    assert LiveHost().main_commits(2) == ["c" * 40, "b" * 40]
    assert [request.full_url for request in asked] == [
        f"{live.GITHUB_API}/commits?sha=main&per_page=2"
    ]
    assert asked[0].get_header("Authorization") is None


HOSTILE_HASHES = ["..", "../../.", "c" * 39, "C" * 40, "c" * 40 + "/..", None]


@pytest.mark.parametrize("sha", HOSTILE_HASHES)
def test_main_commits_github_answers_that_are_not_commit_hashes_are_refused(
    monkeypatch: pytest.MonkeyPatch, sha: object
) -> None:
    github_answers(monkeypatch, [{"sha": "c" * 40}, {"sha": sha}])

    with pytest.raises(HostError, match="could not list main's newest commits from GitHub: it"):
        LiveHost().main_commits(2)


def test_a_token_in_the_environment_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(live.GITHUB_TOKEN_ENV_VAR, "ghp_example")
    asked = github_answers(monkeypatch, [])

    LiveHost().main_commits(2)

    assert asked[0].get_header("Authorization") == "Bearer ghp_example"


def test_github_out_of_reach_names_the_call_that_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    github_answers(monkeypatch, OSError("nodename nor servname provided"))

    with pytest.raises(
        HostError, match="could not read the check runs of abc123 from GitHub: node"
    ):
        LiveHost().check_runs("abc123")


@pytest.mark.parametrize("status", [403, 429])
def test_the_unauthenticated_rate_limit_is_named_with_when_it_resets(
    monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    github_answers(monkeypatch, rate_limited(status, "0"))

    with pytest.raises(HostError) as raised:
        LiveHost().main_commits(20)

    message = str(raised.value)
    assert message.startswith("could not list main's newest commits from GitHub: ")
    assert "unauthenticated rate limit (60 requests an hour) is used up; it resets at " in message
    assert f"${live.GITHUB_TOKEN_ENV_VAR}" in message


def test_another_refusal_says_what_github_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    github_answers(monkeypatch, rate_limited(403, "41"))

    with pytest.raises(HostError, match="GitHub answered 403 rate limit exceeded$"):
        LiveHost().main_commits(20)


@pytest.mark.parametrize(
    ("returncode", "stdout", "state"),
    [
        (0, LAUNCHCTL_RUNNING, JobState(loaded=True, pid=4242)),
        (0, LAUNCHCTL_WAITING, JobState(loaded=True)),
        (live.LAUNCHCTL_NO_SUCH_SERVICE, "Could not find service", JobState(loaded=False)),
    ],
    ids=["running", "loaded, not running", "not loaded"],
)
def test_job_reads_launchctl_print(
    monkeypatch: pytest.MonkeyPatch, returncode: int, stdout: str, state: JobState
) -> None:
    commands_answer(monkeypatch, returncode, stdout)

    assert LiveHost().job(BACKEND.label) == state


def test_a_launchctl_print_that_fails_otherwise_is_a_host_error_not_an_unloaded_job(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands_answer(monkeypatch, 5, stderr="Could not connect to the bootstrap server")

    with pytest.raises(HostError, match="bootstrap server"):
        LiveHost().job(BACKEND.label)


@pytest.mark.parametrize("returncode", sorted(live.LAUNCHCTL_BUSY_CODES))
def test_a_busy_bootstrap_is_a_job_busy_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, returncode: int
) -> None:
    commands_answer(monkeypatch, returncode, stderr="Bootstrap failed: 5: Input/output error")

    with pytest.raises(JobBusy, match="Input/output error"):
        LiveHost().load(tmp_path / f"{BACKEND.label}.plist")


def test_another_bootstrap_failure_is_a_plain_host_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    commands_answer(monkeypatch, 1, stderr="Bootstrap failed: 1: Operation not permitted")

    with pytest.raises(HostError, match="not permitted") as raised:
        LiveHost().load(tmp_path / f"{BACKEND.label}.plist")
    assert not isinstance(raised.value, JobBusy)


def git_answers(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, tuple[int, str, str]]
) -> list[list[str]]:
    """git answering each subcommand (the words after -C and the folder) as given."""
    ran: list[list[str]] = []
    monkeypatch.setattr(live.shutil, "which", lambda name: GIT if name == "git" else None)

    def run(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        ran.append(command)
        returncode, stdout, stderr = answers[" ".join(command[3:])]
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    monkeypatch.setattr(live.subprocess, "run", run)
    return ran


GIT_ON_MAIN = {
    "rev-parse --verify HEAD": (0, f"{HEAD}\n", ""),
    "symbolic-ref --quiet --short HEAD": (0, "main\n", ""),
    "status --porcelain": (0, "", ""),
    "rev-parse --verify --quiet refs/remotes/origin/main": (0, f"{ORIGIN_MAIN}\n", ""),
}


def test_git_state_reads_branch_tree_head_and_origin_main_without_fetching(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ran = git_answers(monkeypatch, GIT_ON_MAIN)

    state = LiveHost().git_state(tmp_path)

    assert state == GitState(branch="main", clean=True, head=HEAD, origin_main=ORIGIN_MAIN)
    assert all(command[:3] == [GIT, "-C", str(tmp_path)] for command in ran)
    assert sorted(" ".join(command[3:]) for command in ran) == sorted(GIT_ON_MAIN)


def test_git_state_reads_a_detached_head_a_dirty_tree_and_no_origin_main(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    git_answers(
        monkeypatch,
        GIT_ON_MAIN
        | {
            "symbolic-ref --quiet --short HEAD": (1, "", ""),
            "status --porcelain": (0, "?? notes.txt\n", ""),
            "rev-parse --verify --quiet refs/remotes/origin/main": (1, "", ""),
        },
    )

    state = LiveHost().git_state(tmp_path)

    assert state == GitState(branch=None, clean=False, head=HEAD, origin_main=None)


def test_git_state_ignores_git_location_variables_and_answers_quickly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(live.shutil, "which", lambda name: GIT if name == "git" else None)
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        monkeypatch.setenv(name, str(tmp_path / "elsewhere"))
    seen: list[dict[str, Any]] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(kwargs)
        returncode, stdout, stderr = GIT_ON_MAIN[" ".join(command[3:])]
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    monkeypatch.setattr(live.subprocess, "run", run)

    LiveHost().git_state(tmp_path)

    assert all(not {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"} & set(kw["env"]) for kw in seen)
    assert all(kw["timeout"] == live.QUICK_COMMAND_TIMEOUT_SECONDS for kw in seen)


def test_git_state_outside_a_checkout_is_a_host_error_with_gits_words(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    refused = "fatal: not a git repository (or any of the parent directories): .git"
    git_answers(
        monkeypatch,
        {command: (128, "", refused) for command in GIT_ON_MAIN},
    )

    with pytest.raises(HostError, match=r"could not read the checkout's HEAD: fatal: not a git"):
        LiveHost().git_state(tmp_path)


def test_git_state_without_git_is_a_host_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(live.shutil, "which", lambda _: None)

    with pytest.raises(HostError, match="git is not installed"):
        LiveHost().git_state(tmp_path)


def test_the_build_creates_installs_runs_and_freezes_with_uv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(live.shutil, "which", lambda _: UV)
    venv = tmp_path / "venv"
    python = str(venv / "bin" / "python")
    ran = commands_answer_each(monkeypatch, {UV: (0, "computer-history @ git+...\n", "")})

    built = LiveHost().build("abc123", venv)

    assert ran == [
        [
            UV,
            "venv",
            "--python",
            live.PYTHON_VERSION,
            "--python-preference",
            "only-managed",
            str(venv),
        ],
        [
            UV,
            "pip",
            "install",
            "--python",
            python,
            f"computer-history @ git+{live.REPO_GIT_URL}@abc123",
        ],
        [str(venv / "bin" / "computer-history"), "--help"],
        [UV, "pip", "freeze", "--python", python],
    ]
    assert built == "computer-history @ git+...\n"


def test_a_built_command_that_does_not_run_fails_the_build(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(live.shutil, "which", lambda _: UV)
    venv = tmp_path / "venv"
    command = str(venv / "bin" / "computer-history")
    commands_answer_each(monkeypatch, {command: (1, "", "ImportError: no module")})

    with pytest.raises(HostError, match="run the built command: ImportError: no module"):
        LiveHost().build("abc123", venv)


def test_a_failed_build_step_names_the_step(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(live.shutil, "which", lambda _: UV)
    commands_answer(monkeypatch, 2, stderr="error: Failed to download Python 3.12")

    with pytest.raises(
        HostError, match="create the virtual environment: error: Failed to download"
    ):
        LiveHost().build("abc123", tmp_path / "venv")


def test_build_without_uv_is_a_host_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(live.shutil, "which", lambda _: None)

    with pytest.raises(HostError, match="uv is not installed"):
        LiveHost().build("abc123", tmp_path / "venv")

    assert not (tmp_path / "venv").exists()


@pytest.mark.parametrize(("returncode", "running"), [(0, True), (live.PGREP_NONE_FOUND, False)])
def test_activitywatch_running_asks_pgrep_for_this_users_app(
    monkeypatch: pytest.MonkeyPatch, returncode: int, running: bool
) -> None:
    ran = commands_answer(monkeypatch, returncode)

    assert LiveHost().activitywatch_running() is running
    ((command),) = ran
    assert command[0] == live.PGREP and command[-1] == live.ACTIVITYWATCH_PROCESS


def test_a_failed_pgrep_is_a_host_error(monkeypatch: pytest.MonkeyPatch) -> None:
    commands_answer(monkeypatch, 3, stderr="pgrep: internal error")

    with pytest.raises(HostError, match="ActivityWatch's process: pgrep: internal error"):
        LiveHost().activitywatch_running()


def test_opening_activitywatch_runs_the_login_agents_command(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran = commands_answer(monkeypatch)

    LiveHost().open_activitywatch()

    assert ran == [list(OPEN_ACTIVITYWATCH)]


def test_a_notification_passes_its_text_as_arguments_never_as_script(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran = commands_answer(monkeypatch)
    message = 'He said "quit" & tell application "Finder" to quit'

    LiveHost().notify(message)

    ((command),) = ran
    assert command[0] == live.OSASCRIPT
    assert command[-2:] == [live.NOTIFICATION_TITLE, message]
    assert all(message not in arg for arg in command[:-1])


def test_notifications_turned_off_post_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    ran = commands_answer(monkeypatch)
    monkeypatch.setenv(live.NOTIFY_ENV_VAR, "0")

    LiveHost().notify("hello")

    assert ran == []


def test_a_notification_osascript_refuses_is_a_host_error(monkeypatch: pytest.MonkeyPatch) -> None:
    commands_answer(monkeypatch, 1, stderr="execution error: Not authorized (-1743)")

    with pytest.raises(HostError, match="post a notification: execution error"):
        LiveHost().notify("hello")


@pytest.mark.parametrize(
    "call",
    [
        lambda host: host.activitywatch_running(),
        lambda host: host.open_activitywatch(),
        lambda host: host.notify("hello"),
    ],
    ids=["pgrep", "open", "osascript"],
)
def test_the_quick_commands_time_out_well_before_a_build(
    monkeypatch: pytest.MonkeyPatch, call: Any
) -> None:
    timeouts: list[float] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        timeouts.append(kwargs["timeout"])
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(live.subprocess, "run", run)

    call(LiveHost())

    assert timeouts == [live.QUICK_COMMAND_TIMEOUT_SECONDS]
    assert live.QUICK_COMMAND_TIMEOUT_SECONDS < live.COMMAND_TIMEOUT_SECONDS


def test_a_hung_osascript_is_a_host_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def hang(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(live.subprocess, "run", hang)

    with pytest.raises(HostError, match="could not post a notification"):
        LiveHost().notify("hello")


def test_the_agent_tree_is_the_hash_github_lists_for_its_source_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listing = [
        {"name": "README.md", "type": "file", "sha": "1" * 40},
        {"name": live.AGENT_SOURCE_FOLDER, "type": "dir", "sha": "2" * 40},
    ]
    asked = github_answers(monkeypatch, listing)

    assert LiveHost().agent_tree("abc123") == "2" * 40
    assert [request.full_url for request in asked] == [f"{live.GITHUB_API}/contents?ref=abc123"]


@pytest.mark.parametrize(
    "answer",
    [[{"name": "README.md", "type": "file", "sha": "1" * 40}], {"message": "Not Found"}],
    ids=["no agent folder", "not a listing"],
)
def test_an_agent_tree_github_does_not_list_is_a_host_error(
    monkeypatch: pytest.MonkeyPatch, answer: object
) -> None:
    github_answers(monkeypatch, answer)

    with pytest.raises(HostError, match="could not read the capture agent's source tree at abc"):
        LiveHost().agent_tree("abc123")


@pytest.mark.parametrize("sha", HOSTILE_HASHES)
def test_an_agent_tree_that_is_not_a_hash_is_a_host_error(
    monkeypatch: pytest.MonkeyPatch, sha: object
) -> None:
    github_answers(monkeypatch, [{"name": live.AGENT_SOURCE_FOLDER, "type": "dir", "sha": sha}])

    with pytest.raises(HostError, match="source tree at abc123 from GitHub: it answered"):
        LiveHost().agent_tree("abc123")


def test_an_agent_tree_out_of_reach_is_a_host_error(monkeypatch: pytest.MonkeyPatch) -> None:
    github_answers(monkeypatch, OSError("nodename nor servname provided"))

    with pytest.raises(HostError, match="source tree at abc123 from GitHub: nodename"):
        LiveHost().agent_tree("abc123")


IDENTITIES = (
    '  1) 0123456789ABCDEF0123456789ABCDEF01234567 "Computer History Code Signing"\n'
    "     1 valid identities found\n"
)
UNTRUSTED_IDENTITY = (
    "Policy: Code Signing\n"
    "  Matching identities\n"
    '  1) 0123456789ABCDEF0123456789ABCDEF01234567 "Computer History Code Signing"'
    " (CSSMERR_TP_NOT_TRUSTED)\n"
    "     1 identities found\n\n"
    "  Valid identities only\n"
    "     0 valid identities found\n"
)


def test_the_agent_toolchain_asks_xcrun_for_swift_and_security_for_any_signing_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran = commands_answer_each(monkeypatch, {live.SECURITY: (0, IDENTITIES, "")})

    LiveHost().check_agent_toolchain()

    assert ran == [
        [live.XCRUN, "--find", "swift"],
        [live.SECURITY, "find-identity", "-p", "codesigning"],
    ]


def test_an_untrusted_self_signed_identity_is_enough_for_the_agent_toolchain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    commands_answer_each(monkeypatch, {live.SECURITY: (0, UNTRUSTED_IDENTITY, "")})

    LiveHost().check_agent_toolchain()


@pytest.mark.parametrize(
    ("answers", "missing"),
    [
        (
            {
                live.XCRUN: (1, "", "xcrun: error: invalid active developer path"),
                live.SECURITY: (0, IDENTITIES, ""),
            },
            ["Swift is not installed (run `xcode-select --install`)"],
        ),
        (
            {live.SECURITY: (0, "     0 valid identities found\n", "")},
            [
                'the signing identity "Computer History Code Signing" is not in your keychain'
                " (create a code-signing certificate of that name in Keychain Access)"
            ],
        ),
        (
            {
                live.XCRUN: (1, "", "xcrun: error: invalid active developer path"),
                live.SECURITY: (0, "     0 valid identities found\n", ""),
            },
            [
                "Swift is not installed (run `xcode-select --install`)",
                'the signing identity "Computer History Code Signing" is not in your keychain'
                " (create a code-signing certificate of that name in Keychain Access)",
            ],
        ),
    ],
    ids=["no swift", "no identity", "neither"],
)
def test_a_missing_agent_toolchain_names_everything_missing_and_how_to_get_it(
    monkeypatch: pytest.MonkeyPatch, answers: dict[str, tuple[int, str, str]], missing: list[str]
) -> None:
    commands_answer_each(monkeypatch, answers)

    with pytest.raises(HostError) as raised:
        LiveHost().check_agent_toolchain()

    assert str(raised.value) == "; ".join(missing)


def source_tarball(commit: str) -> bytes:
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode="w:gz") as archive:
        script = b"#!/bin/sh\necho built\n"
        entry = tarfile.TarInfo(
            f"thewisepup-computer-history-{commit[:7]}/capture-agent/scripts/build.sh"
        )
        entry.size, entry.mode = len(script), 0o755
        archive.addfile(entry, io.BytesIO(script))
    return packed.getvalue()


def tarball_answers(monkeypatch: pytest.MonkeyPatch, answer: bytes) -> list[str]:
    asked: list[str] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        asked.append(request.full_url)
        return io.BytesIO(answer)

    monkeypatch.setattr(live.urllib.request, "urlopen", urlopen)
    return asked


def test_the_agent_is_built_by_its_own_commits_script_from_a_fresh_export(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked = tarball_answers(monkeypatch, source_tarball("abc1234"))
    seen: list[tuple[list[str], dict[str, str]]] = []

    def run(command: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        seen.append((command, dict(options.get("env") or {})))
        if command[0] == "/bin/sh":
            assert Path(command[1]).read_bytes() == b"#!/bin/sh\necho built\n"
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(live.subprocess, "run", run)
    app = tmp_path / "version" / "ComputerHistoryAgent.app"

    LiveHost().build_agent("abc1234", app)

    assert asked == [f"{live.GITHUB_API}/tarball/abc1234"]
    (build, build_env), (copy, _) = seen
    export = Path(build[1]).parents[2]
    assert build == ["/bin/sh", str(export / "capture-agent" / "scripts" / "build.sh")]
    assert build_env["CODESIGN_IDENTITY"] == live.SIGNING_IDENTITY
    assert copy == [live.DITTO, str(export / "capture-agent" / ".build" / app.name), str(app)]
    assert not export.exists()


def test_a_failed_agent_build_is_a_host_error_with_the_builds_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tarball_answers(monkeypatch, source_tarball("abc1234"))
    commands_answer_each(
        monkeypatch, {"/bin/sh": (1, "error: no such module 'CaptureAgent'\n", "")}
    )

    with pytest.raises(
        HostError,
        match="could not build and sign the capture agent at abc1234: error: no such module",
    ):
        LiveHost().build_agent("abc1234", tmp_path / "ComputerHistoryAgent.app")


INSTALL_SCRIPT = (
    Path(__file__).resolve().parents[2] / "capture-agent" / "scripts" / "install-app.sh"
)
FAKE_LABEL = "test.computer-history.fake-agent"
REGISTERED = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
CLOCK_SECONDS = int(REGISTERED.timestamp())
has_plistbuddy = pytest.mark.skipif(
    not Path("/usr/libexec/PlistBuddy").exists(),
    reason="the install script reads the bundle's plists with macOS's PlistBuddy",
)


def agent_app(folder: Path, log: Path, executable: str = "agent", exit_code: int = 0) -> Path:
    """An agent bundle laid out as build.sh does, its install script included, whose executable
    logs each command it is given."""
    app = folder / "ComputerHistoryAgent.app"
    contents = app / "Contents"
    fake_command(
        contents / "MacOS" / executable,
        f'echo "{executable} $*" >> {log}\n[ "$1" = install ] || exit {exit_code}',
    )
    (contents / "Info.plist").write_bytes(
        plistlib.dumps({"CFBundleIdentifier": FAKE_LABEL, "CFBundleExecutable": executable})
    )
    agents = contents / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    (agents / f"{FAKE_LABEL}.plist").write_bytes(plistlib.dumps({"Label": FAKE_LABEL}))
    (contents / "Resources").mkdir()
    (contents / "Resources" / "install-app.sh").write_bytes(INSTALL_SCRIPT.read_bytes())
    return app


def fake_command(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


def fake_macos(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, log: Path, running_from: int
) -> None:
    """launchctl, open, ditto, sleep and date on PATH: launchd shows the job running from the given
    print on, the clock reads CLOCK_SECONDS, and everything but a print is logged, open as the app
    it opens and its arguments."""
    bin_folder = tmp_path / "bin"
    prints = tmp_path / "prints"
    fake_command(
        bin_folder / "launchctl",
        f'if [ "$1" != print ]; then echo "launchctl $*" >> {log}; exit 0; fi\n'
        f"n=$(( $(cat {prints} 2>/dev/null || echo 0) + 1 )); echo $n > {prints}\n"
        f'[ $n -ge {running_from} ] && echo "state = running" || echo "state = waiting"',
    )
    fake_command(
        bin_folder / "open",
        f'while [ "$1" != --args ]; do app="$1"; shift; done; shift\necho "open $app $*" >> {log}',
    )
    fake_command(bin_folder / "ditto", 'cp -R "$1" "$2"')
    fake_command(bin_folder / "sleep", "exit 0")
    fake_command(
        bin_folder / "date",
        f'if [ "$2" = +%s ]; then echo {CLOCK_SECONDS}; else exec /bin/date "$@"; fi',
    )
    monkeypatch.setenv("PATH", f"{bin_folder}:{os.environ['PATH']}")


def test_an_app_that_carries_no_install_script_cannot_install_the_agent(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = agent_app(tmp_path / "version", tmp_path / "log")
    (app / live.AGENT_INSTALL_SCRIPT).unlink()
    ran = commands_answer_each(monkeypatch, {})

    with pytest.raises(HostError, match="carries no Contents/Resources/install-app.sh: it was"):
        LiveHost().install_agent(
            app, tmp_path / "fixed.app", script_from=app, request_screen_recording=True
        )

    assert ran == []


@pytest.mark.parametrize(
    ("code", "raised"), [(3, AgentNotUnregistered), (2, HostError)], ids=["unregister", "register"]
)
def test_a_failed_install_script_is_a_host_error_with_its_exit_status_and_output(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, code: int, raised: type[HostError]
) -> None:
    app = agent_app(tmp_path / "version", tmp_path / "log")
    commands_answer_each(monkeypatch, {"/bin/sh": (code, "", "Operation not permitted\n")})

    with pytest.raises(raised, match=f"its install script exited {code}: Operation not") as found:
        LiveHost().install_agent(
            app, tmp_path / "fixed.app", script_from=app, request_screen_recording=True
        )

    assert type(found.value) is raised


@pytest.mark.parametrize(
    ("printed", "swapped_at"),
    [("Registering at 2026-11-20T12:00:07Z\n", REGISTERED.replace(second=7)), ("", REGISTERED)],
    ids=["printed", "missing"],
)
def test_the_swap_time_is_when_the_install_script_registered_the_agent_else_when_it_ended(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, printed: str, swapped_at: datetime
) -> None:
    app = agent_app(tmp_path / "version", tmp_path / "log")
    commands_answer_each(monkeypatch, {"/bin/sh": (0, f"{printed}Running from x\n", "")})

    at = LiveHost(now=lambda: REGISTERED).install_agent(
        app, tmp_path / "fixed.app", script_from=app, request_screen_recording=True
    )

    assert at == swapped_at


def test_what_a_successful_install_script_reports_on_stderr_is_logged_as_a_warning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    app = agent_app(tmp_path / "version", tmp_path / "log")
    retry = "retry 1: the agent did not start, registered again (could not kickstart x: denied)"
    commands_answer_each(monkeypatch, {"/bin/sh": (0, "Running from x\n", f"{retry}\n")})

    with caplog.at_level(logging.WARNING, logger=live.__name__):
        LiveHost(now=lambda: REGISTERED).install_agent(
            app, tmp_path / "fixed.app", script_from=app, request_screen_recording=True
        )

    (record,) = caplog.records
    assert record.getMessage() == "capture agent install script warned"
    assert record.__dict__["line"] == retry


@has_plistbuddy
@pytest.mark.parametrize("request_screen_recording", [True, False], ids=["asked", "skipped"])
def test_the_install_script_replaces_the_app_and_registers_it_again_until_it_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request_screen_recording: bool
) -> None:
    log = tmp_path / "log"
    app = agent_app(tmp_path / "version", log)
    fixed = agent_app(tmp_path / "Applications", log, executable="old-agent")
    fake_macos(monkeypatch, tmp_path, log, running_from=7)

    at = LiveHost().install_agent(
        app, fixed, script_from=app, request_screen_recording=request_screen_recording
    )

    assert at == datetime.fromtimestamp(CLOCK_SECONDS + 1, UTC)
    asked = [f"open {fixed} request-screen-recording"] if request_screen_recording else []
    assert log.read_text().splitlines() == [
        "old-agent uninstall",
        "agent install",
        f"launchctl kickstart gui/{os.getuid()}/{FAKE_LABEL}",
        "agent uninstall",
        "agent install",
        *asked,
    ]
    assert (fixed / "Contents" / "MacOS" / "agent").is_file()
    assert not (fixed / "Contents" / "MacOS" / "old-agent").exists()


@has_plistbuddy
def test_an_app_without_its_install_script_is_put_back_by_the_newest_apps_script(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = tmp_path / "log"
    older = agent_app(tmp_path / "older", log, executable="older-agent")
    (older / live.AGENT_INSTALL_SCRIPT).unlink()
    newest = agent_app(tmp_path / "newest", log)
    fixed = agent_app(tmp_path / "Applications", log)
    fake_macos(monkeypatch, tmp_path, log, running_from=1)

    LiveHost().install_agent(older, fixed, script_from=newest, request_screen_recording=False)

    assert log.read_text().splitlines() == ["agent uninstall", "older-agent install"]
    assert (fixed / "Contents" / "MacOS" / "older-agent").is_file()


@has_plistbuddy
def test_an_installed_agent_that_cannot_be_unregistered_is_left_as_it_was(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    log = tmp_path / "log"
    app = agent_app(tmp_path / "version", log)
    fixed = agent_app(tmp_path / "Applications", log, executable="old-agent", exit_code=1)
    fake_macos(monkeypatch, tmp_path, log, running_from=1)

    with pytest.raises(AgentNotUnregistered, match="exited 3: could not unregister the installed"):
        LiveHost().install_agent(app, fixed, script_from=app, request_screen_recording=True)

    assert log.read_text().splitlines() == ["old-agent uninstall"]
    assert (fixed / "Contents" / "MacOS" / "old-agent").is_file()


def keychain_answers(
    monkeypatch: pytest.MonkeyPatch, returncode: int = 0, stdout: str = "", stderr: str = ""
) -> list[tuple[list[str], str | None]]:
    ran: list[tuple[list[str], str | None]] = []

    def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        ran.append((command, kwargs.get("input")))
        return subprocess.CompletedProcess(command, returncode, stdout, stderr)

    monkeypatch.setattr(live.subprocess, "run", run)
    return ran


def test_a_keychain_password_is_read_with_security(monkeypatch: pytest.MonkeyPatch) -> None:
    ran = keychain_answers(monkeypatch, stdout="sk-or-v1-abc\n")

    assert LiveHost().keychain_password("Svc", "acct") == "sk-or-v1-abc"
    assert ran == [
        ([live.SECURITY, "find-generic-password", "-s", "Svc", "-a", "acct", "-w"], None)
    ]


def test_a_missing_keychain_entry_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    keychain_answers(
        monkeypatch,
        live.KEYCHAIN_ITEM_MISSING,
        stderr="security: SecKeychainSearchCopyNext: The specified item could not be found in the"
        " keychain.\n",
    )

    assert LiveHost().keychain_password("Svc", "acct") is None


def test_a_keychain_that_refuses_a_read_is_a_host_error(monkeypatch: pytest.MonkeyPatch) -> None:
    keychain_answers(monkeypatch, 36, stderr="security: User interaction is not allowed.\n")

    with pytest.raises(HostError, match='read the Keychain entry "Svc": .*not allowed'):
        LiveHost().keychain_password("Svc", "acct")


def test_a_keychain_password_is_written_through_stdin_never_the_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran = keychain_answers(monkeypatch)

    LiveHost().set_keychain_password("Svc", "acct", "sk-or-v1-secret")

    [(command, stdin)] = ran
    assert command == [live.SECURITY, "-i"]
    hex_key = b"sk-or-v1-secret".hex()
    assert stdin == f'add-generic-password -U -s "Svc" -a "acct" -X {hex_key}\n'


def test_a_refused_keychain_write_names_no_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    hex_key = b"sk-or-v1-secret".hex()
    keychain_answers(monkeypatch, 2, stderr=f"bad item sk-or-v1-secret {hex_key}\n")

    with pytest.raises(HostError) as raised:
        LiveHost().set_keychain_password("Svc", "acct", "sk-or-v1-secret")

    assert (
        str(raised.value) == 'could not write the Keychain entry "Svc": bad item [secret] [secret]'
    )


def test_a_keychain_entry_is_found_without_reading_its_password(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ran = keychain_answers(monkeypatch, stdout='keychain: "login.keychain-db"\n')

    assert LiveHost().has_keychain_password("Svc", "acct")
    assert ran == [([live.SECURITY, "find-generic-password", "-s", "Svc", "-a", "acct"], None)]


def test_a_missing_keychain_entry_is_not_found(monkeypatch: pytest.MonkeyPatch) -> None:
    keychain_answers(monkeypatch, live.KEYCHAIN_ITEM_MISSING)

    assert not LiveHost().has_keychain_password("Svc", "acct")


@pytest.mark.parametrize(
    ("service", "account"),
    [('Svc" -a evil', "acct"), ("Svc", "ac\\ct"), ("Svc\nadd-generic-password", "acct"), ("", "a")],
    ids=["quote", "backslash", "newline", "empty"],
)
def test_a_keychain_name_that_could_break_the_security_line_is_refused(
    monkeypatch: pytest.MonkeyPatch, service: str, account: str
) -> None:
    ran = keychain_answers(monkeypatch)

    with pytest.raises(HostError, match="quote, backslash or control character"):
        LiveHost().set_keychain_password(service, account, "sk-or-v1-secret")

    assert ran == []
