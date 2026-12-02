# Merge risk: which pull requests Brandon reads

Brandon reads as few pull requests as possible. A **two-way door** (easy to
revert) merges itself once CI is green. A **one-way door** (hard to reverse)
waits for him, and the decision box at the top of its description
(`docs/agents/pull-requests.md`) tells him enough to decide without reading
the code.

## The seven one-way triggers

A pull request is one-way when it does any of these. Everything else in the
same area is two-way: the last column says what that costs.

| # | One-way when it | Why a revert doesn't undo it | Example | What we give up |
|---|---|---|---|---|
| 1 | Loses or rewrites stored `observations`: a migration that drops, deletes or updates existing rows, dedup, a rewrite; or captures a new kind of content (a privacy call) | raw rows are immutable, so a lost or rewritten row stays that way | #241 stored every AFK event whole | an additive field that stores a wrong value merges itself; `rebuild-signals` can't fix the raw rows it wrote |
| 2 | Changes the spool record format, or code that deletes spool files | a lost or misread spool record is gone | #240 never reuses a spool file name | a reader refactor that misreads a file merges itself; the file is still on disk until a deleting change runs |
| 3 | Changes the capture agent's signing, entitlements, permissions (TCC), or the watchdog's own code | a capture the Mac stops allowing, or a watchdog that stops watching, loses time nobody backfills | — | the agent's launch, relaunch, LaunchAgents and other sources merge themselves; a break there shows in `status` and the watchdog's alert |
| 4 | Changes code that runs during update or rollback, or the release gate | a broken update can't install the fix for itself | #199 rolls back the backend only | install, and other helpers that update imports (ingest health, the agent swap), merge themselves; a break there can still install the fix by hand |
| 5 | Loosens a guardrail: CI workflows, agent and git hooks, the live-data guard, the release gate, these rules; deletes or moves a test with the code it tests; lowers lint, type or test strictness | the next mistake goes unnoticed | #226 lets agents run status, #202 drops the perf gate | deleting or moving a test on its own merges itself; a test that only tested something by a re-export of its package is missed |
| 6 | Secrets, CI permissions, network exposure (loopback binding), anything published to the public repository (the `pr-evidence` branch); adds or changes a dependency | a leak can't be taken back; a dependency runs code on the Mac | #183 keeps the conflict fixer away from secrets | other `pyproject.toml` edits (mutmut, packaging) merge themselves |
| 7 | Deletes or renames something an outside client calls (an MCP tool, a REST route), or spends money | someone already depends on it | #245 deletes the proof of concept, #222 sets the spend cap | no file defines MCP tools or REST routes on `main` today, so only the classifier catches this; `docs/DESIGN.md` and `GLOSSARY.md` edits merge themselves with a digest line |

Not triggers: tightening a guardrail (though its path still matches, so
Brandon reads it), and checking off a milestone in `docs/milestones.md`.

Three escape hatches make a pull request one-way whatever it touches, and
the box's header names which one and what was unsure:

- the classifier (below) is unsure;
- an agent skipped a review finding;
- the risky part sits behind a `[Gap]` call-out.

## Blast radius

| Blast | Who it hits | How it's fixed |
|---|---|---|
| low | dev, CI or docs only | revert |
| medium | wrong answers from the stable install | revert, then `rebuild-signals` |
| high | capture stops, or the stable install breaks | revert by hand, maybe a reinstall |

## Who merges

| Door | Blast | What happens |
|---|---|---|
| two-way | any | auto-merges on green CI, with a line in the daily digest |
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
  Then it reads the diff for what a path can't say:
  - **Migrations** (trigger 1): a new file under
    `computer_history/store/migrations/` whose SQL, comments aside, has
    `DROP`, `DELETE`, `UPDATE`, `REPLACE` or `TRUNCATE`; or any change to,
    deletion or move of a migration already there. And Python lines added
    under `computer_history/` that delete from, update, replace into, alter
    or drop `observations`, or drop a trigger.
  - **Dependencies** (trigger 6): a requirement in `[project] dependencies`
    or an `optional-dependencies` group that is new or written differently
    (a new version). Removing one is two-way.
  - **Strictness** (trigger 5): under `[tool.pyright]`, `[tool.ruff]` and
    `[tool.pytest.ini_options]`, any setting removed; a list item removed; an
    item added to a list whose name has ignore, exclude, omit, filterwarnings
    or addopts; a new setting, unless it is a level above the lowest
    (`reportX = "error"`, `strictX = true`); a level lowered (`strict` to
    `basic`, `error` to `warning`, `true` to `false`); any other changed
    value, since it can't tell which way it went. The other files that can
    hold these settings (`pyrightconfig.json`, `ruff.toml`, `pytest.ini`,
    `tox.ini`, `setup.cfg`) are path rules.
  - **Tests** (trigger 5): a `tests/**/test_*.py` deleted or moved while a
    file it tests changed: a module it imports from `computer_history`
    (`from a.b import c` counts `a/b.py`, `a/b/__init__.py`, `a/b/c.py` and
    `a/b/c/`), a script it loads, or any file named after it
    (`test_install.py` and `install.py`). The same for a capture agent test,
    `FooTests.swift` and `Foo.swift`.
- **The classifier.** An agent on a fresh context reads the diff and this
  rubric only, writes the decision box, and adds `door:one-way` when any
  trigger or escape hatch applies. Triggers 1 and 7 are about meaning more
  than files, so the classifier is the one that catches a new kind of
  captured content or a renamed tool.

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
