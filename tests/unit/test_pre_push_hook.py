from __future__ import annotations

import subprocess
from pathlib import Path

HOOK = Path(__file__).resolve().parents[2] / ".githooks" / "pre-push"
ZERO = "0" * 40


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


def commit(repo: Path, message: str) -> str:
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def push(repo: Path, sha: str, ref: str = "refs/heads/topic") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(HOOK), "origin", "https://example.invalid/repo.git"],
        cwd=repo,
        input=f"refs/heads/topic {sha} {ref} {ZERO}\n",
        capture_output=True,
        text=True,
    )


def repo_with_main(tmp_path: Path) -> tuple[Path, str]:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    base = commit(tmp_path, "base")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", base)
    return tmp_path, base


def test_a_branch_holding_origin_main_pushes(tmp_path: Path) -> None:
    repo, _ = repo_with_main(tmp_path)
    topic = commit(repo, "topic")

    result = push(repo, topic)

    assert (result.returncode, result.stderr) == (0, "")


def test_a_branch_behind_origin_main_is_refused(tmp_path: Path) -> None:
    repo, base = repo_with_main(tmp_path)
    topic = commit(repo, "topic")
    git(repo, "checkout", "-q", "--detach", base)
    git(repo, "update-ref", "refs/remotes/origin/main", commit(repo, "main moved"))

    result = push(repo, topic)

    assert result.returncode == 1
    assert result.stderr == (
        "pre-push: topic is behind origin/main; run git fetch origin && git merge origin/main\n"
    )


def test_deletes_tags_and_unrelated_branches_push(tmp_path: Path) -> None:
    repo, base = repo_with_main(tmp_path)
    git(repo, "checkout", "-q", "--orphan", "evidence")
    orphan = commit(repo, "screenshots")
    git(repo, "checkout", "-q", "--detach", base)
    git(repo, "update-ref", "refs/remotes/origin/main", commit(repo, "main moved"))

    assert push(repo, ZERO).returncode == 0
    assert push(repo, base, "refs/tags/v1").returncode == 0
    assert push(repo, orphan).returncode == 0


def test_a_clone_without_origin_main_pushes_with_a_warning(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)

    result = push(tmp_path, commit(tmp_path, "first"))

    assert result.returncode == 0
    assert (
        result.stderr
        == "pre-push: no origin/main in this clone, so the push isn't checked against it\n"
    )
