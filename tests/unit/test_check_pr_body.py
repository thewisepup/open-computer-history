"""scripts/check-pr-body: a description has the shape docs/agents/pull-requests.md sets."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scripts.script_import import SCRIPTS, import_script

SCRIPT = SCRIPTS / "check-pr-body"
check_pr_body = import_script("check-pr-body")
REPO = check_pr_body.REPO
CHECKS_DOC = check_pr_body.CHECKS_DOC

DOOR = "- Door: two-way (CI only) · Blast: low (pull requests only)"
GAP = "- [Gap] The spool handoff model check has not been run for the adapter change."
VALID = f"""## What this does

- CI checks each pull request description.

## Why you should care

- A misshapen description fails before review.
{DOOR}

## Call-outs

- [Choice] The check is structural only.

## Risk

- None: two-way door

## Testing

- Unit tests pass, including `test_m4_style`.

<details>
<summary>Check output</summary>

```
M4 ticket 12 in pasted output is fine
```

</details>

## Try it yourself

Nothing to do by hand: all checked above.

<details><summary>Walkthrough</summary>

**New files**

</details>

<details>
<summary>How to review</summary>

Read the script first.

</details>

## Notes

- Ticket 3 of M5. Closes #252.
"""


def check(body: str, paths: list[str] | None = None, labels: set[str] | None = None) -> list[str]:
    return check_pr_body.check(body, paths, labels or set())


def test_a_description_with_the_shape_passes() -> None:
    assert check(VALID) == []
    assert check(VALID.replace("\n", "\r\n")) == []


def test_a_missing_section_is_named() -> None:
    body = VALID.replace("## Risk\n\n- None: two-way door\n\n", "")

    assert check(body) == ["missing section 'Risk'"]


@pytest.mark.parametrize(
    "door",
    [
        "",
        "- Review effort: skim",
        "- Door: one-way | two-way (<trigger or why>) · Blast: low | medium | high (<who it hits>)",
        "```\n- Door: two-way (x) · Blast: low (y)\n```",
    ],
    ids=["missing", "old effort line", "template placeholder", "in a code block"],
)
def test_the_door_and_blast_line_must_pick_one_of_each(door: str) -> None:
    assert check(VALID.replace(DOOR, door)) == [
        "'## Why you should care' has no 'Door: one-way | two-way' with one picked",
        "'## Why you should care' has no 'Blast: low | medium | high' with one picked",
    ]


def test_a_milestone_or_ticket_in_the_top_sections_is_named() -> None:
    body = VALID.replace("- CI checks each", "- M4 ticket 7: CI checks each")

    assert check(body) == [
        "'## What this does' names a milestone or ticket (M4); move it to Notes",
        "'## What this does' names a milestone or ticket (ticket 7); move it to Notes",
    ]


def test_bold_field_names_still_count_as_the_door_line() -> None:
    assert check(VALID.replace(DOOR, "- **Door:** two-way (CI only) · **Blast:** low (CI)")) == []


@pytest.mark.parametrize(
    "chip",
    ["Tested on an M2 MacBook Air", "an M3 Pro", "an Apple M4", "the M1 chip", "an M2 Mac mini"],
)
def test_an_apple_chip_name_is_not_a_milestone(chip: str) -> None:
    assert check(VALID.replace("- CI checks each", f"- {chip}: CI checks each")) == []


def test_a_heading_inside_a_code_block_is_not_a_section() -> None:
    body = VALID.replace("## Risk\n\n- None: two-way door\n\n", "")
    body = body.replace("## Notes\n", "## Notes\n\n```markdown\n## Risk\n```\n")

    assert check(body) == ["missing section 'Risk'"]


HANDOFF = "computer_history/sources/capture_spool/adapter.py"


def with_call_out(item: str) -> str:
    return VALID.replace("## Risk", f"{item}\n\n## Risk")


@pytest.mark.parametrize(
    "item",
    [
        GAP,
        "- [Gap] The spool\n  handoff model check has not been run.",
        "- [Gap] Changes the handoff of spool records; the model check has not been run.",
        "- [Gap] TLA+ not rerun.",
    ],
    ids=["one line", "wrapped", "other word order", "TLA+"],
)
def test_a_gap_item_naming_the_handoff_satisfies_a_handoff_change(item: str) -> None:
    assert check(with_call_out(item), [HANDOFF, "README.md"]) == []


@pytest.mark.parametrize(
    "body",
    [
        VALID.replace("## Notes\n", f"## Notes\n\n{GAP}\n"),
        with_call_out("- [Gap] Needs the real Mac.\n- [Choice] Kept the spool handoff as is."),
    ],
    ids=["gap outside call-outs", "handoff named by another item"],
)
def test_a_spool_handoff_change_needs_a_gap_call_out(body: str) -> None:
    assert check(body, [HANDOFF, "README.md"]) == [
        "'## Call-outs' needs a [Gap] item naming the spool handoff or TLA+, "
        f"since these files are in formal/handoff-paths.txt: {HANDOFF}"
    ]


@pytest.mark.parametrize(
    ("paths", "labels", "passes"),
    [
        ([".github/workflows/ci.yml"], set(), False),
        ([".githooks/pre-push", CHECKS_DOC], set(), True),
        ([".githooks/pre-push"], {check_pr_body.CHECKS_DOC_LABEL}, True),
        (["scripts/ci-changes"], set(), True),
    ],
)
def test_a_workflow_or_hook_change_needs_the_checks_doc(
    paths: list[str], labels: set[str], passes: bool
) -> None:
    problems = check(VALID, paths, labels)

    assert (
        problems == []
        if passes
        else problems
        == [
            f"{paths[0]} changed without docs/agents/checks.md (H5); update it, "
            "or add the checks-doc-unchanged label when nothing it says changed"
        ]
    )


def test_the_sections_the_check_reads_are_in_the_shape() -> None:
    shape = check_pr_body.shape((REPO / check_pr_body.PR_DOC).read_text(encoding="utf-8"))

    assert {check_pr_body.WHY, check_pr_body.CALL_OUTS} <= set(shape)
    assert len(shape) > check_pr_body.PLAIN_SECTIONS


def test_every_handoff_glob_matches_a_tracked_file() -> None:
    text = (REPO / check_pr_body.HANDOFF_PATHS).read_text(encoding="utf-8")
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True
    ).stdout.split()
    globs = check_pr_body.handoff_globs(text)

    assert globs
    assert [g.pattern for g in globs if not any(g.match(path) for path in tracked)] == []


def test_the_command_prints_each_problem_and_exits_1(tmp_path: Path) -> None:
    paths = tmp_path / "paths"
    paths.write_text(f".github/workflows/ci.yml\n{CHECKS_DOC}\n")
    run = [sys.executable, str(SCRIPT), "--paths-file", str(paths)]

    good = subprocess.run(run, input=VALID, capture_output=True, text=True)
    bad = subprocess.run(run, input=VALID.replace(DOOR, ""), capture_output=True, text=True)

    assert (good.returncode, good.stdout) == (0, "check-pr-body: the description has the shape\n")
    assert bad.returncode == 1
    assert len(bad.stdout.splitlines()) == 2
