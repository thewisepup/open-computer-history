# Merge risk: which pull requests Brandon reads

Brandon reads as few pull requests as possible. A **two-way door** merges
itself once CI is green. A **one-way door** waits for him, and the decision
box at the top of its description (`docs/agents/pull-requests.md`) tells him
enough to decide without reading the code. He merges it himself, or approves
it with the `approved` label and it merges itself.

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
| one-way | any | labelled `door:one-way`, auto-merge kept off; listed in the digest's "Waiting on you". Brandon merges it himself, or approves it with the `approved` label and it auto-merges on green CI |

After reading its decision box, Brandon either merges a one-way pull request
himself (the merge button or `gh pr merge`) or approves it with the
`approved` label, below. Nothing else approves it.

## Approving a one-way pull request

```bash
gh pr edit 319 --add-label approved
```

`door` then turns auto-merge on, and the pull request merges itself once CI
is green, with the conflict fixer resolving conflicts meanwhile. A label,
because GitHub won't let him approve his own pull requests and his account
opens every one here.

- **Only Brandon's label counts.** `door` records an approval only when the
  `labeled` event's sender is the repository owner, and only for the head
  the event names, if that is still the head. The record is a comment by
  `github-actions[bot]` that opens with `<!-- approved-sha: <sha> -->`.
  Agents run `gh` with Brandon's login, so GitHub can't tell them from him:
  `.claude/hooks/guard-approved-label.py` blocks agents' Bash calls that add
  the label or write the marker, and agents never add it any other way.
  Like the marker, which any workflow a branch adds could also post as
  `github-actions[bot]`, it guards against accidents and is not a security
  boundary.
- **An approval covers one commit** (`scripts/merge-risk approval`). It
  holds while the label is on, the last time it was added was by Brandon
  (from the issue's events, which nobody can edit), and an unedited
  `github-actions[bot]` comment posted since then holds the marker for the
  current head. So taking the label off and someone else putting it back
  doesn't bring an old approval back. Anyone who can push can edit a bot's
  comment, but the edit changes its `updated_at`, and an edited marker
  counts for nothing.
- **It carries over a conflict fix that only keeps both sides.** The
  conflict fixer's `land` job checks the approval of the tip it merges into.
  When `scripts/merge-resolution` finds the merge only kept both sides of
  each conflict (no line neither side wrote, no side dropped, nothing git
  merged on its own changed, no conflict git can't show as text), and the
  merged diff is one-way for no trigger and path the tip wasn't (the tip
  judged by the rules where it split off, the merge by `main`'s), `land`
  posts the marker for the merge commit before it pushes and leaves
  auto-merge on, and its comment says the approval carried over.
- **Anything else revokes it**: any other push (an agent merging `main` in,
  the hourly conflict routine, GitHub's update-branch button), a conflict fix
  that did more than keep both sides or brought a new one-way reason, the
  label added last by anyone but Brandon, or `door`'s run for his label
  replaced before it ran (GitHub keeps one pending run per group, so a later
  event on the pull request can replace it; he adds the label again). `door`'s next run finds no marker for the head, takes the label
  off, turns auto-merge off and comments why, with the command to approve
  again. Brandon taking the label off withdraws the approval the same way.
- **The Claude app turns auto-merge on**, with the token the conflict fixer
  already gets for its push (the job's OIDC token exchanged at Anthropic's
  endpoint). Auto-merge turned on with `GITHUB_TOKEN` would merge as
  `github-actions`, and that push starts no workflow on `main`: neither the
  CI the release gate reads nor the conflict fixer for the other pull
  requests. `--match-head-commit` refuses to arm a head that moved. When
  `door` can't get the token, it comments, and Brandon merges by hand.
- `door:one-way` stays on: an approved pull request is still one-way, it
  just merges itself. A pull request labelled `no-autofix` gets no conflict
  fixes, so whatever resolves its conflicts revokes the approval.

The order of events, so the approval and `door` never race:

1. Brandon labels head A. `door`'s run for the label posts the marker for A,
   finds A approved and turns auto-merge on.
2. `main` moves and A conflicts. The fixer's `land` job finds A approved and
   the merge M only keeping both sides, posts the marker for M, then pushes M
   (a plain push, so one that lost a race is rejected; a marker for a commit
   that never became the head covers nothing).
3. `door`'s run for M finds the marker and keeps auto-merge on. Without it,
   that run revokes the approval before it reports.
4. `door` is a required check, so auto-merge can't merge a head before
   `door` has run on it, and `door` turns auto-merge off on any head it finds
   no approval for, before it tries to take the label off, so a failed
   revoke still leaves auto-merge off. Each run judges the live head, not the one its event
   named, so a run left over from an older event can't arm or revoke the
   wrong commit, and only the runs for events other than auto-merge turned
   on take the label off, so two runs never revoke twice.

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
  auto-merge off before it reports, and again whenever anyone turns it on,
  unless Brandon's approval covers the head: no agent, routine or fixer can
  re-arm it. It then posts one comment, kept up to date: "One-way door:
  auto-merge is off. Brandon reads the decision box, then merges this himself
  or approves it with `gh pr edit <n> --add-label approved`", with the rules
  that matched; once approved, it says auto-merge is on and what revokes it.
- `door` passes on a one-way pull request. It fails only when it can't do
  its job (it can't judge the diff, label, or turn auto-merge off), so a
  pull request is never merged unjudged.
- Agents never turn auto-merge on for a pull request labelled
  `door:one-way`, never merge one themselves, and never add the `approved`
  label. When Brandon asks an agent to approve one, it gives him the command
  to run.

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
scripts/merge-risk approval --head <sha> --owner thewisepup --labels-file labels.txt \
  --comments-file comments.jsonl --events-file events.jsonl \
  --revocation-file revoked.md                                  # approval=approved|none|revoked
scripts/merge-risk mark --sha <sha> --by label                  # the marker comment door posts
```

The two files hold one JSON object per line, as `door` fetches them
(illustrative):

```json
{"user": "github-actions[bot]", "body": "<!-- approved-sha: 4f1c...e9 -->\nBrandon approved ...", "created_at": "2026-12-02T18:00:05Z", "updated_at": "2026-12-02T18:00:05Z"}
{"event": "labeled", "label": "approved", "actor": "thewisepup", "created_at": "2026-12-02T18:00:00Z"}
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
