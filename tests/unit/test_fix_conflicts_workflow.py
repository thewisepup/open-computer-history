from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = (REPO / ".github" / "workflows" / "fix-conflicts.yml").read_text(encoding="utf-8")


def run_script(name: str) -> str:
    (step,) = [
        s for s in re.split(r"^ {6}- ", WORKFLOW, flags=re.MULTILINE) if f"name: {name}\n" in s
    ]
    body = step.split("run: |\n", 1)[1]
    lines: list[str] = []
    for line in body.splitlines():
        if line.strip() and not line.startswith(" " * 10):
            break
        lines.append(line[10:])
    script = "\n".join(lines) + "\n"
    assert "${{" not in script
    return script


def bash(script: str, cwd: Path, env: dict[str, str]) -> None:
    subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
        cwd=cwd,
        env={**os.environ, **env},
        check=True,
        capture_output=True,
    )


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_only_edited_tracked_files_and_the_report_leave_the_resolver(tmp_path: Path) -> None:
    checkout, before, runner = tmp_path / "checkout", tmp_path / "before", tmp_path / "runner"
    write(before / "pkg" / "a.py", "<<<<<<< conflict\n")
    write(before / "b.py", "x = 1\n")
    write(before / "same.py", "s = 1\n")
    write(before / ".claude" / "settings.json", "{}\n")
    write(checkout / "pkg" / "a.py", "x = 2\n")
    write(checkout / "b.py", "x = 3\n")
    write(checkout / "same.py", "s = 1\n")
    write(checkout / ".claude" / "settings.json", '{"edited": true}\n')
    write(checkout / ".env", "")
    write(checkout / ".env.local", "")
    write(checkout / ".conflict-report.md", "notes\n")
    write(runner / "tracked", "pkg/a.py\0b.py\0same.py\0.claude/settings.json\0")
    os.rename(before, runner / "before")

    bash(run_script("Collect what Claude changed"), checkout, {"RUNNER_TEMP": str(runner)})

    files = runner / "work" / "files"
    assert sorted(str(p.relative_to(files)) for p in files.rglob("*") if p.is_file()) == [
        ".conflict-report.md",
        "b.py",
        "pkg/a.py",
    ]
    assert (runner / "work" / "done").exists()


def merging_repo(tmp_path: Path) -> tuple[Path, Path, dict[str, str]]:
    repo, runner, stubs = tmp_path / "repo", tmp_path / "runner", tmp_path / "bin"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    write(repo / "a.py", "x = 1\n")
    write(repo / "old" / "keep.py", "k = 1\n")
    git(repo, "add", "a.py", "old/keep.py")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "checkout", "-q", "-b", "feature")
    write(repo / "a.py", "x = 2\n")
    git(repo, "commit", "-q", "-am", "ours")
    git(repo, "checkout", "-q", "main")
    write(repo / "a.py", "x = 3\n")
    write(repo / "c.py", "c = 1\n")
    git(repo, "add", "a.py", "c.py")
    git(repo, "commit", "-q", "-m", "theirs")
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    git(repo, "update-ref", "refs/remotes/origin/feature", "feature")
    git(repo, "checkout", "-q", "feature")
    for tool in ("python", "uv"):
        write(stubs / tool, "#!/bin/sh\nexit 0\n")
        (stubs / tool).chmod(0o755)
    write(runner / "work" / "done", "")
    env = {
        "RUNNER_TEMP": str(runner),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "BASE_BRANCH": "main",
        "HEAD_BRANCH": "feature",
        "ATTEMPT": "sonnet",
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
        "GIT_CONFIG_GLOBAL": os.devnull,
    }
    return repo, runner, env


def outcome(runner: Path) -> tuple[str, str]:
    out = runner / "out"
    reason = out / "reason"
    return (
        (out / "status").read_text().strip(),
        reason.read_text().strip() if reason.exists() else "",
    )


def test_the_merge_commit_holds_only_what_the_merge_produced(tmp_path: Path) -> None:
    repo, runner, env = merging_repo(tmp_path)
    write(runner / "work" / "files" / "a.py", "x = 23\n")
    write(runner / "work" / "files" / "old" / "keep.py", "k = 2\n")
    write(repo / ".env", "")
    write(repo / ".env.test.local", "")

    bash(run_script("Apply and check"), repo, env)

    assert outcome(runner) == ("resolved", "")
    assert git(repo, "show", "HEAD:a.py") == "x = 23\n"
    assert git(repo, "show", "HEAD:old/keep.py") == "k = 2\n"
    assert sorted(git(repo, "ls-tree", "-r", "--name-only", "HEAD").split()) == [
        "a.py",
        "c.py",
        "old/keep.py",
    ]


def test_a_file_the_repository_does_not_track_stops_the_fixer(tmp_path: Path) -> None:
    repo, runner, env = merging_repo(tmp_path)
    write(runner / "work" / "files" / "a.py", "x = 23\n")
    write(runner / "work" / "files" / ".env", "")

    bash(run_script("Apply and check"), repo, env)

    assert outcome(runner) == ("needs-you", "extra")
    assert not (repo / ".env").exists()


def test_a_path_neither_side_has_stops_the_fixer(tmp_path: Path) -> None:
    repo, runner, env = merging_repo(tmp_path)
    git(repo, "checkout", "-q", "main")
    git(repo, "mv", "old", "new")
    git(repo, "commit", "-q", "-m", "rename the folder")
    git(repo, "update-ref", "refs/remotes/origin/main", "main")
    git(repo, "checkout", "-q", "feature")
    write(repo / "old" / "added.py", "y = 1\n")
    git(repo, "add", "old/added.py")
    git(repo, "commit", "-q", "-m", "add beside keep")
    git(repo, "update-ref", "refs/remotes/origin/feature", "feature")
    write(runner / "work" / "files" / "a.py", "x = 23\n")
    write(runner / "work" / "files" / "new" / "added.py", "y = 1\n")

    bash(run_script("Apply and check"), repo, env)

    assert outcome(runner) == ("needs-you", "extra")
