from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

from tests.git_repo import git, own_repo_env

REPO = Path(__file__).resolve().parents[2]
WORKFLOW = (REPO / ".github" / "workflows" / "fix-conflicts.yml").read_text(encoding="utf-8")


def run_script(name: str) -> str:
    steps = re.split(r"^ {6}- ", WORKFLOW, flags=re.MULTILINE)
    (step,) = [s for s in steps if f"name: {name}\n" in s]
    lines: list[str] = []
    for line in step.split("run: |\n", 1)[1].splitlines():
        if line.strip() and not line.startswith(" " * 10):
            break
        lines.append(line[10:])
    script = "\n".join(lines) + "\n"
    assert "${{" not in script
    return script


def bash(script: str, cwd: Path, env: dict[str, str]) -> None:
    subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-c", script],
        cwd=cwd,
        env={**own_repo_env(), **env},
        check=True,
        capture_output=True,
    )


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def resolver_checkout(tmp_path: Path) -> tuple[Path, Path]:
    checkout, runner = tmp_path / "checkout", tmp_path / "runner"
    checkout.mkdir()
    runner.mkdir()
    git(checkout, "init", "-q", "-b", "main")
    write(checkout / "pkg" / "a.py", "<<<<<<< conflict\n")
    write(checkout / "b.py", "x = 1\n")
    write(checkout / "same.py", "s = 1\n")
    write(checkout / ".claude" / "settings.json", "{}\n")
    git(checkout, "add", ".")
    git(checkout, "commit", "-q", "-m", "base")
    (tracked_line, _) = run_script("Lay out both sides").split("\n", 1)
    assert "git ls-files" in tracked_line
    bash(tracked_line, checkout, {"RUNNER_TEMP": str(runner)})
    shutil.copytree(checkout, runner / "before", ignore=shutil.ignore_patterns(".git"))
    write(checkout / "pkg" / "a.py", "x = 2\n")
    write(checkout / "b.py", "x = 3\n")
    write(checkout / ".claude" / "settings.json", '{"edited": true}\n')
    for name in (".env", ".env.local", ".env.test.local"):
        write(checkout / name, "")
    return checkout, runner


def collected(runner: Path) -> list[str]:
    files = runner / "work" / "files"
    return sorted(str(p.relative_to(files)) for p in files.rglob("*") if p.is_file())


def test_only_edited_tracked_files_and_the_report_leave_the_resolver(tmp_path: Path) -> None:
    checkout, runner = resolver_checkout(tmp_path)
    write(checkout / ".conflict-report.md", "notes\n")

    bash(run_script("Collect what Claude changed"), checkout, {"RUNNER_TEMP": str(runner)})

    assert collected(runner) == [".conflict-report.md", "b.py", "pkg/a.py"]
    assert not (runner / "work" / "new").exists()
    assert (runner / "work" / "done").exists()


def test_a_file_the_resolver_created_is_flagged_not_carried(tmp_path: Path) -> None:
    checkout, runner = resolver_checkout(tmp_path)
    write(checkout / "pkg" / "created.py", "c = 1\n")

    bash(run_script("Collect what Claude changed"), checkout, {"RUNNER_TEMP": str(runner)})

    assert collected(runner) == ["b.py", "pkg/a.py"]
    assert (runner / "work" / "new").read_text() == "pkg/created.py\n"


def merging_repo(tmp_path: Path, pytest_stub: str = "") -> tuple[Path, Path, dict[str, str]]:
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
    write(stubs / "python", f'#!/bin/sh\ncase "$*" in *pytest*) {pytest_stub} ;; esac\nexit 0\n')
    write(stubs / "uv", "#!/bin/sh\nexit 0\n")
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    write(runner / "work" / "done", "")
    env = {
        "RUNNER_TEMP": str(runner),
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "BASE_BRANCH": "main",
        "HEAD_BRANCH": "feature",
        "ATTEMPT": "sonnet",
        "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}",
    }
    return repo, runner, env


def read_verdict(runner: Path) -> tuple[str, str]:
    out = runner / "out"
    reason = out / "reason"
    return (
        (out / "status").read_text().strip(),
        reason.read_text().strip() if reason.exists() else "",
    )


def outputs(env: dict[str, str]) -> list[str]:
    path = Path(env["GITHUB_OUTPUT"])
    return path.read_text().splitlines() if path.exists() else []


def land_check(repo: Path, runner: Path, env: dict[str, str]) -> list[str]:
    script = run_script("Check the result")
    start = script.index("finish() {")
    finish = script[start : script.index("\n}\n", start) + 3]
    checks = script[script.index("git bundle verify") : script.index('cc="$RUNNER_TEMP')]
    Path(env["GITHUB_OUTPUT"]).unlink()
    bash(finish + checks, repo, {**env, "pkg": str(runner / "out")})
    return outputs(env)


def test_the_merge_commit_holds_only_what_the_merge_produced(tmp_path: Path) -> None:
    repo, runner, env = merging_repo(tmp_path)
    write(runner / "work" / "files" / "a.py", "x = 23\n")
    write(runner / "work" / "files" / "old" / "keep.py", "k = 2\n")
    write(repo / ".env", "")
    write(repo / ".env.test.local", "")

    bash(run_script("Apply and check"), repo, env)

    assert read_verdict(runner) == ("resolved", "")
    assert git(repo, "show", "HEAD:a.py") == "x = 23\n"
    assert git(repo, "show", "HEAD:old/keep.py") == "k = 2\n"
    assert sorted(git(repo, "ls-tree", "-r", "--name-only", "HEAD").split()) == [
        "a.py",
        "c.py",
        "old/keep.py",
    ]
    assert land_check(repo, runner, env) == []


def test_a_file_the_repository_does_not_track_stops_the_fixer_for_good(tmp_path: Path) -> None:
    repo, runner, env = merging_repo(tmp_path)
    write(runner / "work" / "files" / "a.py", "x = 23\n")
    write(runner / "work" / "files" / ".env", "")

    bash(run_script("Apply and check"), repo, env)

    assert read_verdict(runner) == ("needs-you", "extra")
    assert "retry=false" in outputs(env)
    assert not (repo / ".env").exists()


def test_a_file_the_resolver_created_stops_the_fixer(tmp_path: Path) -> None:
    repo, runner, env = merging_repo(tmp_path)
    write(runner / "work" / "files" / "a.py", "x = 23\n")
    write(runner / "work" / "new", "created.py\n")

    bash(run_script("Apply and check"), repo, env)

    assert read_verdict(runner) == ("needs-you", "extra")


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

    assert read_verdict(runner) == ("needs-you", "extra")


def test_land_stops_a_file_the_tests_staged(tmp_path: Path) -> None:
    repo, runner, env = merging_repo(tmp_path, pytest_stub=": > .env && git add .env")
    write(runner / "work" / "files" / "a.py", "x = 23\n")

    bash(run_script("Apply and check"), repo, env)

    assert read_verdict(runner) == ("resolved", "")
    assert land_check(repo, runner, env) == ["outcome=needs-you", "why=extra"]
