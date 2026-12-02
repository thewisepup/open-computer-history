# Where each check runs

Every check runs at one of two stages. Put a new check at the
earliest stage it fits; move it later when it outgrows that stage.

| Stage | Runs | Budget | Holds |
|---|---|---|---|
| Pre-commit hook (`.githooks/pre-commit`) | on every commit, on your machine | seconds; nothing enforces it. A slow unit test is made faster; a test that builds a dataset goes in `tests/data/` | gitleaks on the staged changes, ruff check and format, `pytest -n auto tests/unit` (four workers off CI, capped in `tests/conftest.py`), pyright. It refuses to run while `core.hooksPath` is absolute. Beside it, `.githooks/commit-msg` refuses a ticket or milestone prefix on the subject, and `.githooks/pre-push` refuses to push a branch that lacks `origin/main` as last fetched (it never fetches; a clone without `origin/main` pushes with a warning) |
| Pull request CI (`.github/workflows/ci.yml`) | on every pull request and push to `main` | about 20 min per job | `lint`: ruff check and ruff format --check. `unit`: `pytest -n auto tests/unit`, with its temporary files on tmpfs (`/dev/shm`). `data`: `pytest -n auto --dist worksteal tests/data`, one pytest-xdist worker per core. `poc`: a placeholder that only reports success, since the POC is deleted (see below the table). `secrets`: gitleaks on the history. `typecheck`: pyright (`computer_history` strict, `tests` standard). `changes`: decides which of the others a pull request's diff reaches (see below). `macos-capture-agent-tests`: the Swift tests and a release build of the app bundle, signed ad hoc. `macos-capture-agent-e2e`: the end-to-end check through the real agent |

`main` requires `lint`, `unit`, `data`, `secrets`, `macos-capture-agent-tests` and `macos-capture-agent-e2e` to pass before a merge.
The branch ruleset still requires `poc` too, and so does the release gate of a stable install from before the POC's deletion: the placeholder stays until the stable install has updated past that commit and the ruleset no longer requires it.
`typecheck` and `door` are required on pull requests too; the release gate leaves them out.
`pr-body` is not required yet: Brandon adds it to the ruleset after a week of clean runs.
Push to `main` reruns pull request CI; there is no separate main-only stage.
`scripts/check-changed` (AGENTS.md, "Setup and checks") is a helper for
while you work, not a stage: it gates nothing.

## Skipping what a pull request can't reach

On a pull request, the `changes` job lists the diff's paths with
`scripts/pr-files` and feeds them to `scripts/ci-changes`, and each job runs
only if some path can reach it.
Every push to `main` runs every job, so the release gate always sees a full
run, and a wrong skip shows up on `main` before `install` or `update` takes
that commit.

| Jobs | Skipped when every changed path is |
|---|---|
| `lint`, `unit`, `data`, `poc`, `typecheck` | Markdown or an image, except the docs a test reads (`READ_BY_TESTS`: `docs/DESIGN.md`, `docs/agents/checks.md`) |
| `macos-capture-agent-e2e` | Markdown or an image (test-read docs included), or off the agent -> spool -> ingest -> signals -> status path (`OFF_THE_E2E_PATH`: CLI commands the e2e never runs, `tests/unit/`, most of `tests/data/`, `.claude/`, `formal/`, ...). `stable/`, `host/` and `watchdog/` stay on it: the e2e is the one run of the real host adapter |
| `macos-capture-agent-tests` | outside `capture-agent/` and `fixtures/spool/`, and none of `ci.yml`, `scripts/ci-changes` and `scripts/pr-files` |

`secrets` always runs, and so do `door` and `pr-body`, each in its own
workflow that `scripts/ci-changes` never reaches. A skipped job counts as
passed for the merge rule.
The lists name what is known not to matter, so a new path runs everything
until someone adds it. A diff that can't be read, or a `changes` job that
fails, runs everything too. `tests/unit/test_ci_changes.py` pins the rules and
fails when a test starts naming a Markdown file the first rule would skip.
The Python jobs install with uv (`astral-sh/setup-uv`, no cache: a cold
install takes about 3s).
Installing the agent (`install.sh`) needs a login session and your signing
certificate, so it stays a step you run by hand.

## The merge door

`.github/workflows/door.yml` runs one job, `door`, on every pull request
event that can change its answer: opened, pushed to, reopened, edited, and a
label added or removed. What it holds and why is in
`docs/agents/merge-risk.md`; this is how it runs:

- It triggers on `pull_request_target`, so GitHub runs `main`'s copy of the
  workflow, never the pull request's. It checks out `main` and fetches the
  pull request's head as data only: no code from the pull request runs.
- It runs `main`'s `scripts/merge-risk`: `judge`, then `record` or
  `approved` for the `one-way-ok` fingerprint, then `gate`, whose exit code
  is the check's result.
- It adds labels, removes only `one-way-ok`, and comments, through a token
  that reads the repository and writes pull requests, nothing more.
- Runs for one pull request queue rather than cancel each other, in two
  groups: the run that records `one-way-ok` and every other run, so a later
  event can't drop a waiting record run. It runs in its own workflow, so a label or a description edit doesn't rerun or cancel
  CI, and a label the job adds itself starts no new run, since GitHub doesn't
  run workflows for its own token's events.
- A change to `door.yml` or the script takes effect only once it is on
  `main`.

## The pull request description

`.github/workflows/pr-body.yml` runs one job, `pr-body`, on every pull
request event that can change its answer: opened, pushed to, reopened,
edited, and a label added or removed. It reads the description and labels
from the API into files, never into the shell, lists the changed paths with
`scripts/pr-files`, and runs `scripts/check-pr-body`, which fails, one line
per problem, when:

- a section of the shape in `docs/agents/pull-requests.md` is missing, or
  the Why section lacks a Door and Blast line with one value picked for each;
- one of the top five sections names a milestone or ticket (`M4`,
  `ticket 3`) outside code and collapsed evidence;
- a changed file matches `formal/handoff-paths.txt` and Call-outs has no
  `[Gap]` naming the spool handoff or TLA+;
- a file under `.github/workflows/` or `.githooks/` changed without this doc
  (H5), unless the pull request carries the `checks-doc-unchanged` label.

When the paths can't be listed, it checks the description alone. It runs
its own workflow, like `door`, so a description edit doesn't rerun or cancel
CI. Its token only reads. `scripts/check-pr-body --paths-file <file>
--labels-file <file> < body.md` runs it locally.

## Merge conflicts

`.github/workflows/fix-conflicts.yml` is not a check and never blocks a
merge. On every push, its `find` job lists the open pull requests based on the
pushed branch that now conflict. It takes only Brandon's own pull requests,
skips forks and the `no-autofix` label, and starts one dispatched run per
pull request. Code Claude writes never runs on a runner that holds a
secret, and only `land` pushes:

- `sonnet` has Claude Code resolve the conflicts at medium effort. Claude
  gets Read, Edit, Write, Glob and Grep and no shell, so nothing it writes
  runs there. Both sides of each conflict and their history are laid out as
  files for it. Its job token is read-only. The job uploads the files Claude
  changed.
- `check-sonnet` holds no secret. It applies those files to the merge, runs
  ruff and `tests/unit`, commits the merge and bundles it.
- If that fails, `opus` and `check-opus` do the same at high effort, with
  the first attempt's report or failing check as notes.
- `land` runs no AI and none of the pull request's code. On a fresh runner
  it checks the bundle again: a merge of the branch's current tip and the
  base, no conflict markers and no secrets. Then it judges the result with
  the default branch's `scripts/merge-resolution` and `scripts/merge-risk`
  (the rules come from the base branch), in a step that holds no secret.
  Either one failing stops it before the push.
- If the door is one-way, `land` adds `door:one-way` and removes
  `one-way-ok` before the push, so nothing can merge in the gap and an
  approval never covers a merge Claude wrote. Labels only go up. It leaves
  auto-merge as it was and pushes with the Claude GitHub App's token (a plain
  push, never forced, so CI starts, and the door check runs again).

`scripts/merge-resolution` compares the merge with git's own automatic merge
of the same two parents, so the files it looks at are only the ones the
resolution wrote; a file git merged cleanly never counts. The door is one-way
after the merge when any of these hold:

- the pull request already has `door:one-way`;
- `merge-risk` matches a one-way path on the merged diff, or can't judge it;
- the resolution invented a line: one that no version of its file on either
  side has, spaces aside, so reordering lines or keeping both sides of a list
  doesn't count;
- the resolution dropped one side of a conflict: it keeps none of the lines
  only that side wrote, or brings back every line a side only deleted.

The comment says, per file, how it was resolved (kept both sides, took one
side whole, which lines are new), then the door: two-way, and auto-merge
carries it on green CI with no review asked; or one-way and why ("became
one-way during conflict resolution: ..."), that the door check waits for
`one-way-ok`, and that the description's Risk section should quote the
comment. A file the resolution wrote under `.github/`, `.githooks/` or
`.claude/` still stops the fixer. #202 stopped on that check by mistake: it
used to list every file that differed from both parents, so `ci.yml`, which
both sides had changed and git merged cleanly, looked like Claude's work.

A real disagreement, or any failed check, gets a comment saying why the
fixer stopped, no push, and the `no-autofix` label. On a pull request based
on `main`, that label hands it to the hourly conflict routine. Claude's
notes in that comment are redacted, cut to 40 lines and put in a code block.

`.github/workflows/digest.yml` runs its one job, `digest`, once a day,
without AI or a checkout. It comments on the open issue titled "Auto-merge
digest" (creating it when there is none) one line per pull request merged
since its last comment that never carried `one-way-ok`:
`#n title — <Door · Blast line from the description>`. A day with none
posts nothing. Its token writes issues and reads pull requests.

- It runs on Brandon's subscription (the `CLAUDE_CODE_OAUTH_TOKEN` secret)
  through the Claude GitHub App.
- Every action in these workflows is pinned to a commit SHA, with its
  tag in a trailing comment.
- The Claude action only runs the copy of the workflow on `main`, so a change
  to this file can only be tested after it merges.
- `gh workflow run fix-conflicts.yml -f pr=<number>` runs it by hand, label or
  not; on a pull request without conflicts it does nothing.

## Choosing a stage

- **Pre-commit** holds checks that are fast, deterministic and local: no
  network, no Swift build, no dataset builds. It catches what would otherwise
  be pushed broken.
- **Pull request CI** holds everything that must pass before a merge and fits
  its budget. A check here is a merge gate, so it must give the same answer on
  every run.
