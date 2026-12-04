"""Every repo path an agent-facing doc names in backticks exists."""

from __future__ import annotations

import functools
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SPAN = re.compile(r"`([^`\n]+)`")
FENCE = re.compile(r"^```.*?^```", re.MULTILINE | re.DOTALL)
SUBSTITUTION = re.compile(r'^"?\$\((.*)\)"?$')
LINE_REF = re.compile(r"(::|:\d|#).*$")
PATH_LIKE = re.compile(r"/|\.(md|py|sh|json|jsonl|toml|txt|ya?ml|swift|tla|cfg|plist)$")
NOT_A_REPO_PATH = re.compile(r"^[~/$.-]|[<>*{}\[\]|$]|://")
PACKAGE = "computer_history/"
NOT_REPO_FILES = {
    "origin/main": "a git branch",
    "claude/": "the branch prefix cloud routines push to",
    "thewisepup/open-computer-history": "the GitHub repository",
    "astral-sh/setup-uv": "a GitHub Action",
    "CONTEXT.md": "named to say there is none; GLOSSARY.md stands in",
    "computer-history-dev/": "the dev log folder under ~/Library/Logs",
    "ComputerHistory-dev/": "the dev data folder",
    "eval/": "the eval folder in dev's data folder",
    "versions/": "the stable install's builds in the live folder",
    "backups/daily/": "a folder in the data folder",
    "backups/pre-update/": "a folder in the data folder",
    "spool/": "the spool folder beside a database",
    "unreadable/": "where ingest sets aside spool files it cannot read",
    "ingest-health.json": "a state file in the data folder",
    "installed-agent.json": "a state file in the data folder",
    "update-log.jsonl": "a state file in the data folder",
    "watchdog.json": "a state file in the data folder",
    "20261118T090100.000Z.jsonl": "an example spool file name",
    "mutants/": "scripts/mutate.sh writes it, untracked",
    "mutants/matrix.json": "scripts/mutate.sh writes it, untracked",
    "mutants/report.md": "scripts/mutate.sh writes it, untracked",
    "output/verify": "chv's untracked transcript folder",
    "manifest.json": "a file a dataset build writes",
    "run.txt": "a transcript a chv run writes",
    "01-build-db.txt": "a transcript a chv run writes",
    "NN-watch.txt": "a transcript a chv run writes",
}


@functools.cache
def _tracked() -> frozenset[str]:
    files = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout.split()
    folders = {str(parent) for name in files for parent in Path(name).parents}
    return frozenset(files) | folders


def _docs() -> list[Path]:
    found = [
        *REPO.glob("*.md"),
        *(REPO / "docs" / "agents").glob("*.md"),
        *(REPO / ".claude" / "skills").glob("*/SKILL.md"),
        *(REPO / ".claude" / "agents").glob("*.md"),
    ]
    return sorted(path for path in found if str(path.relative_to(REPO)) in _tracked())


DOCS = _docs()


def _named_paths(doc: Path) -> list[str]:
    paths = []
    for span in SPAN.findall(FENCE.sub("", doc.read_text(encoding="utf-8"))):
        word = SUBSTITUTION.sub(r"\1", span.split()[0]).strip("\"'")
        token = LINE_REF.sub("", word).rstrip(".,;:")
        if PATH_LIKE.search(token) and not NOT_A_REPO_PATH.search(token.removeprefix("./")):
            paths.append(token.removeprefix("./"))
    return paths


def _exists(path: str, doc: Path) -> bool:
    name = path.rstrip("/")
    if "/" not in path:
        return any(Path(known).name == name for known in _tracked())
    beside = f"{doc.parent.relative_to(REPO)}/"
    return any(f"{base}{name}" in _tracked() for base in ("", beside, PACKAGE))


@pytest.mark.parametrize("doc", DOCS, ids=[str(doc.relative_to(REPO)) for doc in DOCS])
def test_every_path_a_doc_names_exists(doc: Path) -> None:
    bad = sorted(
        {
            path
            for path in _named_paths(doc)
            if path not in NOT_REPO_FILES and not _exists(path, doc)
        }
    )
    assert not bad, (
        f"{doc.relative_to(REPO)} names paths that are not in the repo (from its root, its own"
        f" folder or {PACKAGE}): fix them, or add them to NOT_REPO_FILES with the reason: {bad}"
    )


def test_every_non_file_exemption_is_still_named() -> None:
    named = {path for doc in DOCS for path in _named_paths(doc)}
    assert sorted(set(NOT_REPO_FILES) - named) == []
