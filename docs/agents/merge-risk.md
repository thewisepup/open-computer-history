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
| 1 | Loses, rewrites, merges or drops stored rows (a lossy migration, dedup), or changes what is written to `observations`: a new column filled in, a new kind of captured content (also a privacy call) | raw rows are immutable, so a row lost or written in a new shape stays that way | #241 stored every AFK event whole | a new table or column outside `observations`; a signals change, which `rebuild-signals` redoes |
| 2 | Changes what is written to, read from or deleted in the spool: the record format, file naming, or when files are deleted or held | a lost or misread spool record is gone | #240 never reuses a spool file name | code that only uses what the spool handed over, like dropping an unread field from commit results (#303) |
| 3 | Changes how capture starts or keeps running: the agent's launch and relaunch, its watchers (focus changes, the capture loop), LaunchAgents, signing, entitlements, permissions (TCC), or the watchdog | time not captured can't be backfilled | #242 relaunches the capture agent from one place | what happens to a capture once it is taken; `status` and its display |
| 4 | Takes away the stable install's way back by design: removes rollback, `restore` or the pre-update backup, or makes `update` unable to take a newer commit | a broken update can't install the fix for itself | — | a bug in update, install or rollback code: the fake-host tests of that code gate it, among them a round trip (update, roll back, then take the next fix), so it merges itself with blast high |
| 5 | Loosens a guardrail: removes or weakens a check, a hook, a required test, a CI step, or a lint, type or test setting; deletes a test while the code it tests stays; or changes the merge rules or the live-data guard at all | the next mistake goes unnoticed | #226 lets agents run status, #202 drops the perf gate | adding or tightening a check; deleting a test together with the code it tested |
| 6 | Secrets, CI permissions, network exposure (loopback binding), anything published to the public repository (the `pr-evidence` branch) | a leak can't be taken back | #183 keeps the conflict fixer away from secrets | adding, upgrading or removing a dependency: CI catches a break and a revert undoes it |
| 7 | Deletes or renames an interface an outside caller uses (an MCP tool, a REST route), changes `docs/agents/public-interface.json`, or spends money | someone already depends on it | #245 deleted the proof of concept's tools and routes, #222 set the spend cap | CLI commands; `docs/DESIGN.md`, `GLOSSARY.md`, `docs/PRD.md`, `docs/milestones.md` and every other doc, even when they define new fields (#311) |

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
  it adds applies only once it merges. Every rule there names its trigger.
  The listed paths are the spool's own code (2), capture's launch, watchers,
  signing, permissions and watchdog (3), the merge rules and the live-data
  guard, which are one-way whatever the change (5), config files that would
  override `pyproject.toml`'s strictness (5), secrets files (6) and the
  interface snapshot (7). Then it reads the diff for what a path can't say:
  - **Observations** (trigger 1): a new file under
    `computer_history/store/migrations/` whose SQL, comments aside, has
    `DROP`, `DELETE`, `UPDATE`, `REPLACE` or `TRUNCATE`, or alters
    `observations`; any change to, deletion or move of a migration already
    there; Python lines added under `computer_history/` that delete from,
    update, replace into, alter or drop `observations`, or drop a trigger;
    and an added or removed line that inserts into `observations`.
  - **Strictness** (trigger 5): under `[tool.pyright]`, `[tool.ruff]` and
    `[tool.pytest.ini_options]`, any setting removed; a list item removed; an
    item added to a list whose name has ignore, exclude, omit, filterwarnings
    or addopts; a new setting, unless it is a level above the lowest
    (`reportX = "error"`, `strictX = true`); a level lowered (`strict` to
    `basic`, `error` to `warning`, `true` to `false`); any other changed
    value, since it can't tell which way it went.
  - **Workflows, git hooks and test conftests** (triggers 5 and 6): a file
    under `.github/` ending `.yml` or `.yaml`, under `.githooks/`, or named
    `conftest.py` under `tests/`, that is deleted; or that loses or changes
    a line other than a blank or `#` comment, since it can't tell whether the
    line was loosened; or that gains `continue-on-error`, `paths-ignore`,
    `branches-ignore`, `--no-verify`, `--exit-zero`, `collect_ignore`,
    `--deselect`, `-p no:` or `|| true`. A workflow line added that uses a
    secret, grants write access or uses `pull_request_target` is trigger 6.
    Pure additions otherwise (a new step, job or hook command) are two-way.
  - **Tests** (trigger 5): a `tests/**/test_*.py` or capture agent
    `FooTests.swift` deleted, unless the pull request also deletes a file it
    tests: a module it imports from `computer_history` (`from a.b import c`
    counts `a/b.py`, `a/b/__init__.py`, `a/b/c.py` and `a/b/c/`), a script it
    loads, or any file named after it (`test_install.py` and `install.py`,
    `FooTests.swift` and `Foo.swift`). A moved test is still there when it
    lands in `tests/unit/`, `tests/data/` or its own folder; moved anywhere
    else (`tests/perf/`, out of `tests/`) it counts as deleted. A test file
    that gains `@pytest.mark.skip`, `@pytest.mark.xfail` or `XCTSkip` is one-way.
- **The classifier.** An agent on a fresh context reads the diff and this
  rubric only, writes the decision box or the two-way line with its blast,
  and adds `door:one-way` when a trigger applies, or an escape hatch at
  medium or high blast. It catches what the floor can't: a new kind of
  captured content, a loosened check the diff checks miss (a step given an
  `if:` that skips it, a test function deleted from a file that stays, the
  release gate's check list or `scripts/ci-changes` skipping more), and a
  stable-install change that takes away the way back.

`tests/unit/test_public_interface.py` reads every MCP tool (`@x.tool`) and
REST route (`@x.get("/path")` and the other methods) declared in
`computer_history/` and the repository's top-level Python files, and fails
until `docs/agents/public-interface.json` matches. Updating the snapshot is
what makes the pull request one-way (trigger 7). The proof of concept that
defined the last ones was deleted in #245, so the snapshot is empty until the
rewrite's server adds some. Routes are recorded as written in the decorator,
without a router's prefix.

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
