# Where each check runs

Every check runs at one of two stages. Put a new check at the
earliest stage it fits; move it later when it outgrows that stage.

| Stage | Runs | Budget | Holds |
|---|---|---|---|
| Pre-commit hook (`.githooks/pre-commit`) | on every commit, on your machine | seconds; nothing enforces it. A slow unit test is made faster; a test that builds a dataset goes in `tests/data/` | gitleaks on the staged changes, ruff check and format, `pytest -n auto tests/unit` (four workers off CI, capped in `tests/conftest.py`), pyright. It refuses to run while `core.hooksPath` is absolute. Beside it, `.githooks/commit-msg` refuses a ticket or milestone prefix on the subject, and `.githooks/pre-push` refuses to push a branch behind `origin/main` |
| Pull request CI (`.github/workflows/ci.yml`) | on every pull request and push to `main` | about 20 min per job | `lint`: ruff check and ruff format --check. `unit`: `pytest -n auto tests/unit`, with its temporary files on tmpfs (`/dev/shm`). `data`: `pytest -n auto --dist worksteal tests/data --durations=15`, one pytest-xdist worker per core, printing its 15 slowest tests. Its temporary files stay on disk: timed side by side on tmpfs, it ran about 20% slower (275s against 330s), since its time goes to CPU, building datasets, not to disk. `poc`: a placeholder that only reports success, since the POC is deleted (see below the table). `secrets`: gitleaks on the history. `typecheck`: pyright (`computer_history` strict, `tests` standard). `changes`: decides which of the others a pull request's diff reaches (see below). `macos-capture-agent-tests`: the Swift tests and a release build of the app bundle, signed ad hoc. `macos-capture-agent-e2e`: the end-to-end check through the real agent |

`main` requires `lint`, `unit`, `data`, `secrets`, `macos-capture-agent-tests` and `macos-capture-agent-e2e` to pass before a merge.
The branch ruleset still requires `poc` too, and so does the release gate of a stable install from before the POC's deletion: the placeholder stays until the stable install has updated past that commit and the ruleset no longer requires it.
`typecheck` and `door` are required on pull requests too; the release gate leaves them out.
`pr-body` is not required yet: Brandon adds it to the ruleset after a week of clean runs.
Push to `main` reruns pull request CI; there is no separate main-only stage.
`scripts/check-changed` (AGENTS.md, "Setup and checks") is a helper for
while you work, not a stage: it gates nothing.
`scripts/ci-timings` prints each job's and step's median, p90 and max over
recent CI runs (`--runs`, `--branch`; each rerun counts as a sample): run it
before and after a change meant to make CI faster.

## Skipping what a pull request can't reach

On a pull request, the `changes` job lists the diff's paths with
`scripts/pr-files` and feeds them to `scripts/ci-changes`, and each job runs
only if some path can reach it.
Every push to `main` runs every job, so the release gate always sees a full
run, and a wrong skip shows up on `main` before `install` or `update` takes
that commit.

| Jobs | Skipped when every changed path is |
|---|---|
| `lint`, `unit`, `poc`, `typecheck` | Markdown or an image, except the docs a test reads (`READ_BY_TESTS`: `docs/DESIGN.md`, `docs/agents/checks.md`) |
| `data` | Markdown or an image (test-read docs excepted), or code `tests/data` never runs (`OFF_THE_DATA_PATH`: `tests/unit/`, `capture-agent/`, `formal/`, hooks and agent config except the `chv` scripts, `scripts/` except `ci-changes` and `pr-files`, the four non-CI workflows, `model_eval/`, `host/live.py`, `stable/` except `layout.py`, and the CLI commands `agent_guard`, `backfill`, `backup`, `classify`, `install`, `logs`, `rebuild`, `update`, `watchdog`). `classify/` stays on it: `status` reads its settings and spend |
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
event that can change its answer: opened, pushed to, reopened, edited, a
label added or removed, and auto-merge turned on. What it does to a one-way
pull request and why is in `docs/agents/merge-risk.md`; this is how it runs:

- It triggers on `pull_request_target`, so GitHub runs `main`'s copy of the
  workflow, never the pull request's. It checks out `main` and fetches the
  pull request's head as data only: no code from the pull request runs.
- It runs `main`'s `scripts/merge-risk`: `judge` for the log (the floor,
  `docs/agents/merge-risk.md`), then `notice`, which prints the comment
  for a one-way pull request, listing what its decision box is missing,
  and nothing for a two-way one. When it prints one, the next steps label,
  handle Brandon's `approved` label with `merge-risk mark` and `approval`,
  run `gh pr merge --disable-auto` and check auto-merge is off unless the
  head is approved, then post or edit the comment marked
  `<!-- door-notice -->`. Any failed step fails the check, except turning
  auto-merge on for an approved head, which comments instead.
  `docs/agents/merge-risk.md`, "Approving a one-way pull request", has the
  approval's rules and the order of its steps.
- Its token writes pull requests (labels, comments) and contents, which
  turning auto-merge off needs, and gets an OIDC token, exchanged for the
  Claude app's token to turn auto-merge on; the checkout keeps no
  credentials.
- Runs for one pull request queue rather than cancel each other, in two
  groups: auto-merge turned on, and every other event, so turning auto-merge
  off never waits behind another run. Only the second group posts the
  comment, so two runs never post it twice. It runs in its own workflow, so a label
  or a description edit doesn't rerun or cancel CI, and a label the job adds
  itself starts no new run, since GitHub doesn't run workflows for its own
  token's events.
- A change to `door.yml` or the script takes effect only once it is on
  `main`.

## The pull request description

`.github/workflows/pr-body.yml` runs one job, `pr-body`, on every pull
request event that can change its answer: opened, pushed to, reopened,
edited, and a label added or removed. It runs `scripts/check-pr-body` on the
description, the labels and the paths from `scripts/pr-files`; the script's
docstring and its messages are the rules. A workflow or hook change that
leaves this doc true takes the `checks-doc-unchanged` label. It runs in its
own workflow, like `door`, so a description edit doesn't rerun or cancel CI,
and its token only reads.

## The auto-merge digest

`.github/workflows/digest.yml` runs one job, `digest`, once a day, with no
AI. It checks out `scripts/merge-risk` and `scripts/waiting-on-you` from the
default branch and runs no pull request's code. Its token reads the
repository and pull requests and writes issues.

- It finds the issue titled "Auto-merge digest" in any state, creating it
  the first time, and reopens it when it comments.
- It comments every pull request merged since the window the last digest
  covered, up to 15 minutes ago so search has indexed it, that lacked
  `door:one-way` when it merged, the ones that auto-merged:
  `#n title — <its two-way line>`. A day with nothing to list comments
  nothing; the next digest covers it.
- It rewrites the issue body's "Waiting on you" list of open `door:one-way`
  pull requests, and mentions Brandon for new `hold` calls and long waits,
  with [`scripts/waiting-on-you`](../../scripts/waiting-on-you): its
  docstring and tests hold the rules. When the list's markers in the body
  are broken, the step fails rather than guess.
- Pull request text reaches it only through files, never the shell or a
  step output.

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
  files for it. Its job token is read-only. The job uploads only the files
  the repository already tracks that Claude changed, plus its report, and
  flags any file Claude created.
- `check-sonnet` holds no secret. It applies those files to the merge, stages
  them with `git add -u`, runs ruff and `tests/unit`, commits the merge and
  bundles it. It stops with `extra` when Claude created a file, the upload
  holds an untracked file, or the merge adds a path neither branch has (git
  placing a new file in a folder the base branch renamed).
- If that fails, `opus` and `check-opus` do the same at high effort, with
  the first attempt's report or failing check as notes. An `extra` stop
  skips them, since a second attempt would hit it again.
- `land` runs no AI and none of the pull request's code. On a fresh runner
  it checks the bundle again: a merge of the branch's current tip and the
  base, with no conflict markers and no path neither branch has (`extra`,
  since the tests ran the branch's code after the first check). Then, in a step that holds no secret, it
  runs the default branch's [`scripts/merge-resolution`](../../scripts/merge-resolution)
  and `scripts/merge-risk judge` (rules from the base branch) on the merge.
  Only fixed tokens from them reach the step's outputs, never a path.
- It stops before the push on a path with a control character, a secret, a
  file the resolution wrote under `.github/`, `.githooks/` or `.claude/`, or
  a script that fails.
- When Brandon's approval carries over (`merge-resolution`'s
  `approval=carries`; `docs/agents/merge-risk.md` says when), it posts the
  approval marker for the merge commit before the push.
- If the door is one-way, it adds `door:one-way` and, unless the approval
  carried over, turns auto-merge off before the push, and checks both took;
  turning it off is why its token also writes contents. It pushes with the
  Claude GitHub App's token: a plain push, never forced, so CI and the door
  check run again.

`scripts/merge-resolution` holds the rules for when a resolution turns the
door one-way: anything changed outside the conflicts, a conflict git can't
show as text, a line in a conflict that neither side wrote there, or a
conflict side dropped whole. Its tests build each case as a real conflict.

The comment gives one line per file on how it was resolved, then the door.
Two-way: auto-merge carries it on green CI, with no review asked. One-way:
why ("became one-way during conflict resolution: ..."), that auto-merge is
off and Brandon merges it himself, and that the description's decision box
should quote the comment. On an approved one, whether the approval carried
over, and if not, the command to approve again.

A real disagreement, or any failed check, gets a comment saying why the
fixer stopped, no push, and the `no-autofix` label. On a pull request based
on `main`, that label hands it to the hourly conflict routine. Claude's
notes in that comment are redacted, cut to 40 lines and put in a code block.

- It runs on Brandon's subscription (the `CLAUDE_CODE_OAUTH_TOKEN` secret)
  through the Claude GitHub App.
- Every action in these workflows is pinned to a commit SHA, with its
  tag in a trailing comment.
- The Claude action only runs the copy of the workflow on `main`, so a change
  to this file can only be tested after it merges.
- `gh workflow run fix-conflicts.yml -f pr=<number>` runs it by hand, label or
  not; on a pull request without conflicts it does nothing.
- What the fixer gives up on, the hourly conflict routine picks up:
  `docs/agents/conflict-routine.md`.

## Choosing a stage

- **Pre-commit** holds checks that are fast, deterministic and local: no
  network, no Swift build, no dataset builds. It catches what would otherwise
  be pushed broken.
- **Pull request CI** holds everything that must pass before a merge and fits
  its budget. A check here is a merge gate, so it must give the same answer on
  every run.
