# Pull requests

Every pull request description opens with a decision box, then follows this
shape. Brandon reads the box to decide whether to merge, skims the top
sections to flag anything wrong, then opens the collapsed sections for
detail. Write in plain bullets for a reviewer who has not seen the work. The
`pr-body` check (`docs/agents/checks.md`) fails a description that drops a
section or doesn't open with a filled-in box.

## Writing rules

- Bullets, one idea each, one or two lines long. No paragraphs.
- The box and the top four sections use plain words. Leave out function
  names, internal terms, milestone and ticket numbers. If a sentence only
  makes sense to someone who read the code, rewrite it or move it into the
  Walkthrough.
- Say each thing once and in one place.
- A section that does not apply says "None". Never drop a section.

## The decision box

The first lines of the description, before **What this does**. The door and
blast are as `docs/agents/merge-risk.md` defines them.

A two-way door gets one line:
`✅ **Two-way, merges itself.** Blast: low | medium | high (<who it hits>)`.

A one-way door gets the box, with every item in this order:

```markdown
> 🚪 **Needs your OK: one-way (<trigger name>)**
> - **Decide:** <a yes/no question about your world, not about code>
> - **Why you should care:** <what this touches in your day, in user terms>
> - **If wrong:** <what you'd see>
> - **My call:** approve | hold — <one reason>
> - **Undo:** <what reverting costs, and anything it leaves behind>
> - ✅ <each thing a test or command run for this change proves>
> - ❌ <each thing nothing proves: the [Gap]s>
> - **Approve:** merge it yourself, or `gh pr edit <number> --add-label approved`
```

- The header names the trigger. When an escape hatch made it one-way, it
  says which and what was unsure, e.g. "one-way (unsure: whether the new
  field changes stored rows)".
- **My call** is `approve` or `hold`, then the reason. The daily digest
  lists every waiting box and mentions Brandon for a `hold`.
- Each ✅ is backed by output in Testing; a claim nothing ran is a ❌.
- A conflict fixer's resolution goes in as a ✅ or ❌ line, quoting its
  comment.
- What the `door` check requires of the box is in
  `docs/agents/merge-risk.md`.

Illustrative, for #240 (never reuse a spool file name):

```markdown
> 🚪 **Needs your OK: one-way (spool deletion)**
> - **Decide:** Should ingest delete a spool file only when it is still the exact file it read?
> - **Why you should care:** two ingests at once plus a clock set back could silently delete
>   captured activity nobody had read yet; nothing reported it.
> - **If wrong:** captured window text or screenshots stop showing up for a stretch of the day,
>   and status reports nothing wrong.
> - **My call:** approve — the agent never reuses a name now and both new tests failed before.
> - **Undo:** revert and update; any file deleted wrongly in between is gone for good.
> - ✅ 270 Swift tests and 26 end-to-end tests pass; both new tests failed without the fix.
> - ❌ The TLA+ model of the handoff changed and hasn't been checked (`formal/check.sh`).
> - **Approve:** merge it yourself, or `gh pr edit 240 --add-label approved`
```

## The shape

1. **What this does**: 2 to 5 bullets on what changes, starting with what
   behaves differently. For example, "The backend runs from a stable install
   that only takes commits that passed CI", not "Implements M4".
2. **Why you should care**: 1 to 3 bullets on what this gets you, by kind of
   change:
   - feature: what the user can now do, or no longer has to worry about;
   - refactor: what got simpler and why it is simpler;
   - schema or storage change: the effect on performance and on features;
   - fix: what was broken and who it hit.
3. **Call-outs**: one sentence per item, each tagged:
   - `[Action]` something you must do (merge order, a new dependency, steps
     after merging), in one line; the steps themselves go in Try it yourself;
   - `[Choice]` a judgment call you might overrule, stated as what was chosen;
   - `[Gap]` something no automated check covers (needs the real Mac, a
     permission, a TLA+ run, a later ticket).

   Write "None" when there are none. No rationale paragraphs: if the reason
   takes more than a clause, it goes in the Walkthrough.
4. **Testing**: what was run and the verdict, in 2 to 4 bullets. For example,
   "CI green (9/9)" or "ran install, update and a forced fallback against an
   isolated run; the fallback restored the backup". Then the evidence,
   collapsed, pasted from real runs and never summarised:
   - the final lines of each check command;
   - where CLI behaviour changed, a transcript of the real commands against
     an isolated run (`.claude/skills/verify-computer-history/scripts/chv help`);
   - screenshots where there is something to see (a notification, a menu,
     `status` output, an app window), taken from isolated or synthetic runs
     only, never live data, since the repository is public. Upload them to the
     `pr-evidence` branch under `<pr-number>/` and embed them as
     `![what it shows](https://github.com/thewisepup/open-computer-history/blob/pr-evidence/<pr-number>/<file>.png?raw=true)`;
   - the test that fails without the change;
   - review findings and what was done about each.
5. **Try it yourself**: what only you can check, as copy-paste steps from the
   `pr-checklist` skill. Each step says whether it runs in the dev checkout or
   the stable install, the exact command, what to expect and how long to wait.
   Steps needed after merging (`computer-history update`, reinstalling the
   capture agent, a permission or a re-login) go under **After merging**.
   Anything a command can show is checked by the agent and lands in Testing
   instead. With nothing left for you, write "Nothing to do by hand: all
   checked above."
6. **Walkthrough**, collapsed, written with the `pr-walkthrough` skill:
   - **New files**: each file created and why it exists.
   - **Data models**: record formats, tables and types created or changed,
     each with a sample value before and after.
   - **Workflow**: how the code flows end to end, as numbered steps.
   - **Key functions**: the high-level functions and methods added, and what
     each does.
7. **How to review**, collapsed: the order to read files in, and what is
   skim-only (fixtures, generated output, renames).
8. **Notes**: bookkeeping. The milestone or spec, "folds the milestone's
   stack into one PR", `Closes #…`, and follow-ups.

## Example

Illustrative, the top of a refactor:

```markdown
✅ **Two-way, merges itself.** Blast: medium (wrong answers from the stable install until a revert)

## What this does
- Only the ActivityWatch adapter reads ActivityWatch now. Ingest, backfill
  and the tests all go through the same two calls.
- Six helpers that leaked out of the adapter are now private.
- No change to what is captured or stored.

## Why you should care
- There is one place that decides where to resume reading ActivityWatch, so
  the tests exercise exactly what production runs.

## Call-outs
- [Choice] Kept `pull.py` as its own file rather than merging it into a
  ~300-line adapter.
- [Action] Conflicts with #127 in two export lists: keep #127's names.
```

## Keeping the diff reviewable

- A rename or other mechanical change goes in its own commit with nothing
  else in it.
- A pull request with more than about 600 changed lines of hand-written code
  is split before review.
- `.github/pull_request_template.md` holds the same headings and box, and
  `tests/unit/test_standards.py` fails when the two drift.
