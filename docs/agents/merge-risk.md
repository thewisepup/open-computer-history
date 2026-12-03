# Merge risk: which pull requests Brandon reads

Brandon reads as few pull requests as possible. A **two-way door** merges
itself once CI is green. A **one-way door** waits for him, and the decision
box at the top of its description (`docs/agents/pull-requests.md`) tells him
enough to decide without reading the code.

The door is decided by blast radius and by whether a revert undoes the
damage. A pull request is one-way only when it can stop capture, lose or
corrupt stored data, or break the stable install with no working way to
install the fix; or when the damage stays after a revert: raw rows written in
a new shape, a leak, an outside caller broken. Everything else is two-way,
even in a sensitive file, and the daily digest lists it with its blast.

## The seven one-way triggers

| # | One-way when it | Why a revert doesn't undo it | Example | Two-way in the same area |
|---|---|---|---|---|
| 1 | Loses, rewrites or drops stored rows, or changes what is written to `observations` (also a privacy call when it is a new kind of content) | raw rows are immutable, so a row lost or written in a new shape stays that way | #241 stored every AFK event whole | a new table or column outside `observations`; a signals change, which `rebuild-signals` redoes |
| 2 | Changes what is written to, read from or deleted in the spool | a lost or misread spool record is gone | #240 never reuses a spool file name | code that only uses what the spool handed over, like dropping an unread field from commit results (#303) |
| 3 | Changes how capture starts or keeps running | time not captured can't be backfilled | #242 relaunches the capture agent from one place | what happens to a capture once it is taken; `status` and its display |
| 4 | Takes away the stable install's way back by design | a broken update can't install the fix for itself | — | a bug in update, install or rollback code: its fake-host tests gate it, among them a round trip (update, roll back, then take the next fix), so it merges itself with blast high |
| 5 | Loosens a guardrail, deletes a test while the code it tests stays, or touches the rules that judge pull requests, the live-data guard, the release gate or the scripts that pick which CI jobs run | the next mistake goes unnoticed | #226 lets agents run status, #202 drops the perf gate | adding or tightening a check; deleting a test together with the code it tested |
| 6 | Secrets, CI permissions, network exposure (loopback binding), anything published to the public repository | a leak can't be taken back | #183 keeps the conflict fixer away from secrets | adding, upgrading or removing a dependency: CI catches a break and a revert undoes it |
| 7 | Deletes or renames an interface an outside caller uses (an MCP tool, a REST route), or spends money | someone already depends on it | #245 deleted the proof of concept's tools and routes, #222 set the spend cap | CLI commands; every doc, even one that defines new fields (#311) |

`merge-risk-paths.txt` lists the files behind each trigger the floor checks
by path.

Not triggers, so two-way:

- Docs of any kind, including what DESIGN.md or GLOSSARY.md mean.
- Wrong answers from the stable install with no data lost, like a
  classifier bug: a revert and `rebuild-signals` fix it (blast medium).
- Update, install and rollback code (blast high, gated by its tests).
- Dependency additions and upgrades.
- Tightening a guardrail.

Three escape hatches make a pull request one-way when its blast is
**medium or high**:

- the classifier (below) is unsure;
- an agent declined a review finding;
- the risky part sits behind a `[Gap]` call-out.

At low blast they don't change the door: a declined finding stays listed in
the description's review findings, and a `[Gap]` stays in its call-outs. The
`[Gap]` that `pr-body` requires for the spool handoff files
(`formal/handoff-paths.txt`) counts the same way, so a low-blast change near
the spool (#303) stays two-way. #302, a refactor of log summaries with
declined findings, was low blast and two-way. When a hatch does apply, the
box's header names it and what was unsure.

## Blast radius

| Blast | Who it hits | How it's fixed |
|---|---|---|
| low | dev, CI, tests or docs only | revert |
| medium | wrong answers from the stable install, no data lost | revert, then `rebuild-signals` |
| high | capture stops, stored data is lost or rewritten, or the stable install breaks | revert, then update; by hand or a reinstall if the fix path is gone |

## Who merges

| Door | Blast | What happens |
|---|---|---|
| two-way | low, medium or high | auto-merges on green CI, with a line in the daily digest saying its blast and who it hits |
| one-way | any | labelled `door:one-way`, auto-merge kept off; Brandon merges it himself, listed in the digest's "Waiting on you" |

Brandon approves a one-way pull request by merging it, with the merge button
or `gh pr merge`, after reading its decision box. Nothing else approves it.

## How a pull request is judged

Two judges, and either can make it one-way; neither can make it two-way again.

- **The floor.** `scripts/merge-risk judge` lists the files a pull request
  changes against `origin/main` and matches them against
  `merge-risk-paths.txt`, read from `origin/main`, never from the pull
  request. A pull request can't loosen the rules it is judged by, and a rule
  it adds applies only once it merges. Every rule names a trigger from the
  script's `Trigger` enum. Then it reads the diff for what a path can't say,
  each check a function in the script:
  - **Observations** (trigger 1, `lossy_migrations`, `lossy_code`): a
    migration that drops or rewrites rows or alters `observations`, an
    applied migration touched, or code that rewrites `observations` or
    changes the line that inserts into it. A payload built elsewhere and
    passed to an unchanged insert, the shape #241 had, is left to the
    classifier.
  - **Strictness** (trigger 5, `loosens`): a lint, type or test setting
    removed, lowered, or added below the top of its scale (pyright passes on
    a warning), or changed in a way it can't rank.
  - **Workflows, git hooks and test conftests** (triggers 5 and 6,
    `guardrail_reasons`): one deleted, moved where git or GitHub no longer
    runs it, made unexecutable, losing or changing a line, or gaining a
    softener (`SOFTENS`); a workflow line that uses a secret or write access
    (`GRANTS`). A pure addition is two-way.
  - **Tests** (trigger 5, `deleted_test_reasons`, `guardrail_reasons`): a
    test deleted while the code it tests stays, moved out of the stages that
    run on every pull request, or skipped (`SKIPS_TEST`).
- **The classifier.** An agent on a fresh context reads the diff and this
  rubric only, writes the decision box or the two-way line with its blast,
  and adds `door:one-way` when a trigger applies, or an escape hatch at
  medium or high blast. It catches what the floor can't: a new kind of
  captured content, a loosened check the diff checks miss (a step given an
  `if:` that skips it, a test function deleted from a file that stays), and
  a stable-install change that takes away the way back.

`tests/unit/test_public_interface.py` fails until
`docs/agents/public-interface.json` matches the MCP tools and REST routes in
the code (its docstrings say how it reads them). Updating the snapshot is
what makes the pull request one-way (trigger 7). It is empty until the
rewrite's server adds some: #245 deleted the last ones.

The door is judged again after every conflict-resolving push, with the rules
on `main` as they are then and the pull request's new diff. A pull request
becomes one-way when `main` moved code into a one-way path, when the
resolution adapts to a one-way change on `main`, when the resolution writes
lines neither side had, or when `main`'s rule list grew.

## The label and what keeps a pull request from auto-merging

- `door:one-way`: added by the `door` check (`docs/agents/checks.md`) when
  the floor matches, by the classifier, or after a conflict fix that turned
  the door one-way. Automation never removes it, so a pull request that was
  one-way once stays one-way.
- On a pull request that is one-way or carries the label, `door` turns
  auto-merge off before it reports, and again whenever anyone turns it on:
  no agent, routine or fixer can re-arm it. It then posts one comment, kept
  up to date: "One-way door: auto-merge is off. Brandon merges this himself
  after reading the decision box", with the rules that matched.
- `door` passes on a one-way pull request. It fails only when it can't do
  its job (it can't judge the diff, label, or turn auto-merge off), so a
  pull request is never merged unjudged.
- Agents never turn auto-merge on for a pull request labelled
  `door:one-way`, and never merge one themselves.

A one-way pull request's description should open with the decision box, with
a trigger in the header and Decide, Why you should care, If wrong, My call
and Undo in that order. My call is approve or hold, then a reason. `door`
doesn't fail for a gap; it lists what the box is missing in its comment. A
value that is only a placeholder (TBD, N/A, None, a `<hint>`, in bold or
backticks or not) counts as empty; a sentence that starts with "None of" is
real content.

## Running it yourself

```bash
scripts/merge-risk judge                       # origin/main...HEAD, rules from origin/main
scripts/merge-risk judge --base main --head my-branch
scripts/merge-risk notice --labels-file labels.txt --body-file body.md   # door's comment, empty if two-way
```

Illustrative output for a branch that edits the spool's deleting code and
drops a ruff rule:

```text
2 spool deletion: computer_history/sources/capture_spool/spool.py (computer_history/sources/capture_spool/spool.py)
5 guardrail: pyproject.toml (loosens tool.ruff.lint.select)
door=one-way
```

And for one that removes a CI step (real output, from the
`ci-step-removed` case in `tests/unit/test_merge_risk.py`):

```text
5 guardrail: .github/workflows/ci.yml (removes or changes a line: - run: pyright)
door=one-way
```
