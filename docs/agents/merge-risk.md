# Merge risk: which pull requests Brandon reads

Brandon reads as few pull requests as possible. A **two-way door** (easy to
revert) merges itself once CI is green. A **one-way door** (hard to reverse)
waits for him, and its Risk section (`docs/agents/pull-requests.md`) tells him
enough to judge the merge without reading the code.

## The seven one-way triggers

A pull request is one-way when it does any of these:

| # | Trigger | Why a revert doesn't undo it | Example |
|---|---|---|---|
| 1 | Changes what gets written to `observations`: new fields, stored differently, deduplicated | raw rows are immutable, so a revert leaves two shapes in the table forever | #241 stores every AFK event whole |
| 2 | Touches the spool handoff: the agent's spool writer, the spool adapter, the record fixture, file naming | a lost or misread spool record is gone | #240 never reuses a spool file name |
| 3 | Could make capture stop or skip: the agent's launch and relaunch, watchers, permissions, LaunchAgents, the agent's sources and scripts | time not captured can't be backfilled | #242 relaunches the agent from one place |
| 4 | Changes the update, install or rollback path, refactors included | a broken update can't install the fix for itself | #199, #243, #214, #200 |
| 5 | Loosens a guardrail: the live-data guard, agent hooks, git hooks, required checks, CI workflows, safety tests, these rules | the next mistake goes unnoticed | #226 lets agents run status, #202 drops the perf gate |
| 6 | Secrets, CI permissions, network exposure (loopback binding), anything published to the public repository (the `pr-evidence` branch) | a leak can't be taken back | #183 keeps the conflict fixer away from secrets |
| 7 | A product or money decision: deleting an interface something calls (an MCP or REST tool), changing what `docs/DESIGN.md` or `GLOSSARY.md` means, spend caps | someone already depends on it | #245 deletes the proof of concept, #222 sets the spend cap |

Not triggers: tightening a guardrail (though its path still matches, so
Brandon reads it), and checking off a milestone in `docs/milestones.md`.

Three escape hatches make a pull request one-way whatever it touches:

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
| two-way | low or medium | auto-merges on green CI, silently |
| two-way | high | auto-merges on green CI, with a line in the daily digest |
| one-way | any | waits for Brandon's `one-way-ok` label |

## How a pull request is judged

Two judges, and either can make it one-way; neither can make it two-way again.

- **The path floor.** `scripts/merge-risk judge` lists the files a pull
  request changes against `origin/main` and matches them against
  `merge-risk-paths.txt`, read from `origin/main`, never from the pull
  request. A pull request can't loosen the rules it is judged by, and a rule
  it adds applies only once it merges. Every rule there names its trigger.
  Triggers 1 and 7 are about meaning more than paths, so the floor catches
  only their obvious files.
- **The classifier.** An agent on a fresh context reads the diff and this
  rubric only, writes the pull request's Door and Blast line and its Risk
  section, and adds `door:one-way` when any trigger or escape hatch applies.

The door is judged again after every conflict-resolving push, with the rules
on `main` as they are then and the pull request's new diff. A pull request
becomes one-way when `main` moved code into a one-way path, when the
resolution adapts to a one-way change on `main`, when the resolution writes
lines neither side had, or when `main`'s rule list grew.

Moving a file away counts as deleting it, so moving a test out of
`tests/` (or within it) is one-way like deleting it.

## The labels and what holds a pull request

- `door:one-way`: added by the `door` check (`docs/agents/checks.md`) when
  the path floor matches, or by the classifier. Automation never removes it.
- `one-way-ok`: added by Brandon alone, after reading. When he adds it,
  `door` records a fingerprint of the pull request's own change (the
  `git patch-id` of its diff against `main`, without context lines) in a
  comment; when anyone else's account adds it, `door` removes it. On every
  later run, `door` removes `one-way-ok` when the change no longer matches
  the newest fingerprint, or none was recorded: a push that changes what the
  pull request does needs a fresh read. A merge of `main`, even one that
  touches lines near the change, or a force-push of the same change, keeps
  it. Only a bot comment that is exactly the record counts, so a comment
  quoting one (test output in a conflict fixer's comment) doesn't.
- Agents never add `one-way-ok`. Brandon's global hook,
  `~/.claude/hooks/guard-main.py`, blocks `gh pr edit --add-label one-way-ok`
  and the `gh api` call that posts that label. It guards against accidents
  and is not a security boundary: agents act through Brandon's own `gh`
  login, so GitHub can't tell whose hand added the label.

While a pull request carries `door:one-way`, `door` fails until it also
carries `one-way-ok` and its Risk section has every item from the pull
request template filled in (`docs/agents/pull-requests.md`). "Not proven"
and "Merge-conflict resolution" may say None; the others may not. A value
that is only a placeholder (TBD, N/A, None, in bold or backticks or not)
counts as empty; a sentence that starts with "None of" is real content.

## Running it yourself

```bash
scripts/merge-risk judge                       # origin/main...HEAD, rules from origin/main
scripts/merge-risk judge --base main --head my-branch
```

Illustrative output for a branch that edits the spool adapter:

```text
2 spool handoff: computer_history/sources/capture_spool/spool.py (computer_history/sources/capture_spool/**)
door=one-way
```
