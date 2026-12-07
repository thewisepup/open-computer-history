# computer-history CLI

The command line for the local activity store: it ingests settled
ActivityWatch events and the capture agent's spool into SQLite and reports on
what is stored. Each command parses its flags, calls one function in the
layers below and formats the result; `computer_history/cli/__init__.py` maps
the modules. This page shows how to run each command and what it prints.
`docs/DESIGN.md` has the full rules for the stable install's commands
(`install`, `update`, `rollback`, `backup`, `restore`: §8.5), `watchdog`
(§8.6) and `status` (§8.7).

Run it as `.venv/bin/computer-history`, or bare `computer-history` with the
venv activated (or aliased). `-h` on any command prints its flags.

## Profiles: stable and dev

Every run is **dev** unless its code runs from the stable install: a version
folder under `~/Library/Application Support/ComputerHistory/versions/` that
carries the `installed` marker. A checkout, a worktree, an editable install, a
`pip install .` into a venv, or a version folder without the marker is dev.
`computer-history install` sets the stable install up and links it on the
PATH as `~/.local/bin/computer-history`; the checkout's
`.venv/bin/computer-history` stays dev.

| | dev | stable |
|---|---|---|
| Data folder | `~/Library/Application Support/ComputerHistory-dev/` | `~/Library/Application Support/ComputerHistory/` (the live folder) |
| Database, spool, screenshots | `history.db`, `spool/`, `screenshots/` in that folder | the same, in the live folder |
| Live folder | refused | its own |
| ActivityWatch | reads the live one | reads the live one |

`--db-path`, `$COMPUTER_HISTORY_DB`, `--spool-path` and `$COMPUTER_HISTORY_SPOOL`
still win over the defaults, but dev refuses, with exit code 1, any of them
inside the live folder, including through a symlink or in another letter case.
The screenshots sit beside the database, so the database's refusal covers them.
The capture agent writes into the live folder, so a dev `ingest` with no flags
reads ActivityWatch and an empty dev spool. `dev build-db` opens neither
the database nor the spool, so it is never refused;
`dev snapshot` is the one command that reads live data from dev.

Every command's first line names the profile, the version (stable) or the
checkout's branch and commit (dev), and what the command uses. Real output,
home shortened to `~`:

```
$ computer-history status
Profile dev (branch 103-dev-profile-data-folder at f8ea2fb), database ~/Library/Application Support/ComputerHistory-dev/history.db
...
$ computer-history --db-path ~/Library/Application\ Support/ComputerHistory/history.db ingest
Profile dev (branch 103-dev-profile-data-folder at f8ea2fb), database refused
refused: ~/Library/Application Support/ComputerHistory/history.db is in the live data folder ~/Library/Application Support/ComputerHistory. This run is dev (its code is a checkout or worktree, not the stable install), and dev never uses live data. Leave --db-path and $COMPUTER_HISTORY_DB unset to use ~/Library/Application Support/ComputerHistory-dev/history.db, or run the stable install's computer-history.
```

Stable prints `Profile stable (version 1a2b3c4), database ~/Library/Application Support/ComputerHistory/history.db`.
Dev reads the branch and commit from the checkout's `.git` without running
git: `(branch main, no commits yet)` before the first commit, `(detached at
<commit>)` on a detached HEAD, `(an installed copy, not a checkout)` for a copy
in a venv's `site-packages`, and `(not a git checkout)` otherwise.

## install and uninstall — the stable install

```bash
brew install uv                      # once: install builds with uv
.venv/bin/computer-history install   # from a checkout; safe to re-run
computer-history uninstall           # LaunchAgents, versions and the link; never the data
```

`install` builds the newest `main` commit that passed the release gate
(`RELEASE_GATE` in `computer_history/stable/gate.py`) into
`versions/<short commit>/`, points `current` at it, links
`~/.local/bin/computer-history` and
loads the backend, daily backup, watchdog, hourly classification and ActivityWatch
LaunchAgents. Run
again with a current version, it skips GitHub and `uv` and only repairs the
link and the plists. Real output through the CLI with the test
suite's fake host adapter, in a temporary home (live folder shortened to
`.../ComputerHistory`):

```
$ .venv/bin/computer-history install
Profile dev (branch 106-install-stable at f3eb7a0), stable install ~/Library/Application Support/ComputerHistory
Release gate: lint, unit, data, secrets, macos-capture-agent-tests, macos-capture-agent-e2e
  skipped 5e26ac9: unit failure
Installed version 572c48b (commit 572c48b111111111111111111111111111111111)
  current       .../ComputerHistory/current -> .../ComputerHistory/versions/572c48b
  PATH link     ~/.local/bin/computer-history -> .../ComputerHistory/current/venv/bin/computer-history
  LaunchAgent   io.github.thewisepup.computer-history.ingest loaded: computer-history ingest --watch, restarted by launchd at most every 30s
  LaunchAgent   io.github.thewisepup.computer-history.backup loaded: computer-history backup, daily at 03:00 and at login
  LaunchAgent   io.github.thewisepup.computer-history.watchdog loaded: computer-history watchdog, every 60s
  LaunchAgent   io.github.thewisepup.computer-history.classify loaded: computer-history classify --once, hourly and at login, a run missed asleep on wake
  LaunchAgent   io.github.thewisepup.computer-history.activitywatch loaded: /usr/bin/open -g -b net.activitywatch.ActivityWatch, once at login
```

Offline, without `uv`, with no passing commit among the newest 20, or when a
file can't be written, it exits 1 and removes whatever it created. A file at
`~/.local/bin/computer-history` that is not the install's own link is refused,
never replaced. `$GITHUB_TOKEN`, when set, lifts GitHub's 60-requests-an-hour
limit.

```
install failed: uv is not installed (install it with `brew install uv`) (nothing was changed)
```

`uninstall` removes the LaunchAgents, the link (only when it is the install's
own), `current` and `versions/`, and keeps the data, logs and backups.

## --spool-reads — what this code reads from the spool

```bash
computer-history --spool-reads
```

Prints the spool version and record kinds this code's backend reads, as one
JSON line, and exits before any command runs (no profile line, no database).
It is hidden from `--help`: nothing in this code reads the answer, but stable
versions from before rollback stopped moving the capture agent ask it of
every version they build, and fail the build without it. Real output:

```
{"spool_version": 1, "kinds": ["capture", "excluded", "paused", "resumed", "slept", "woke", "screenshot"]}
```

## update and rollback — moving the stable install

```bash
computer-history update              # to the newest main commit that passed the release gate
computer-history update --wait 1800  # wait up to 30 minutes for the first cycle (default 600s)
computer-history rollback            # back to the previous version; no network
```

`update` only moves forward. It builds the new commit beside `current` (and
its capture agent, when `capture-agent/` changed), takes a pre-update backup,
switches `current` and restarts the backend, then waits for the backend's
first ingest cycle. The hourly classification job is stopped through the
backup and the switch with the backend. An ok cycle keeps the new version,
loads any LaunchAgent whose plist is missing or written differently by the
code running `update`, starts classification again and swaps a changed
capture agent; a failed, crashed or missing cycle falls back to the old
version and starts classification there. **A long migration needs a longer `--wait`.** Exit codes: 0 updated
(or already up to date), 1 failed or fell back, 3 the capture agent fell back,
130 interrupted. Every update, fallback and rollback appends a line to
`update-log.jsonl` in the live folder, and `status` shows the last one.
`docs/DESIGN.md` §8.5 has every step and branch.

Real output through the CLI with the test suite's fake host adapter:

```
$ computer-history update
Profile stable (version 572c48b), stable install .../ComputerHistory
Release gate: lint, unit, data, secrets, macos-capture-agent-tests, macos-capture-agent-e2e
  skipped 9f0e1d2: unit failure
Updated to version 8d23e3a (commit 8d23e3a222222222222222222222222222222222) from 572c48b
  backup        .../ComputerHistory/backups/pre-update/history-2026-11-20T191952-572c48b.db (schema v5)
  first cycle   completed; the backend deletes stored spool files again
  current       .../ComputerHistory/current -> .../ComputerHistory/versions/8d23e3a
  previous      572c48b (rollback returns to it)
  agent         updated and verified: the new capture agent records
$ computer-history update
Profile stable (version 8d23e3a), stable install .../ComputerHistory
Release gate: lint, unit, data, secrets, macos-capture-agent-tests, macos-capture-agent-e2e
Update to version 9f0e1d2 fell back: the backend crashed before its first ingest cycle
  backup        .../ComputerHistory/backups/pre-update/history-2026-11-20T191952-8d23e3a.db (schema v5)
  database      kept as it is (the schema did not change)
  backend       restarted on 8d23e3a; it reads the spool files it kept again
```

`rollback` points `current` at the previous version and restarts the backend;
running it twice returns to where it started. The capture agent stays as it
is: a spool file holding a record kind or spool version the older backend
can't read has its other records stored and is moved to `spool/unreadable/`,
never deleted. Once a version that reads it is current again, move the file
back into `spool/` to ingest it. Output from the tests' fake host
(illustrative names):

```
$ computer-history rollback
Profile stable (version 8d23e3a), stable install .../ComputerHistory
Rolled back to version 572c48b from 8d23e3a
  previous      8d23e3a (rollback again returns to it)
  agent         left as it is (8d23e3a's build)
  backend       restarted
  note: spool files 572c48b can't read are moved to .../ComputerHistory/spool/unreadable/, not deleted
```

It never restores a backup, so when the database's schema is newer than the
previous version opens, it refuses (illustrative):

```
rollback failed: the database is at schema v6, newer than version 572c48b can open (v5); put its pre-update backup back first with `computer-history restore .../backups/pre-update/history-2026-11-20T191952-572c48b.db`, then roll back (nothing was changed)
```

`install`, `uninstall`, `update`, `rollback`, `install-agent` and a stable `restore` take turns
on one lock on the live folder; a second one exits 1 at once (`update refused:
another install, uninstall, update, rollback or restore is using
.../ComputerHistory; run it again once that one has finished`).

## check-agent-install — guarding the capture agent's hand install

```bash
capture-agent/scripts/install.sh            # runs the guard first; a refusal stops it before the build
capture-agent/scripts/install.sh --force    # passes --force on: install anyway, listing what was skipped
.venv/bin/computer-history check-agent-install [--force]   # the guard alone
```

The capture agent's install script asks this command first. It allows the
install only when all of these hold for the checkout the command's own code
runs from (whatever the current directory; `GIT_DIR` and friends are ignored):

| Condition | Unmet when | Fix it names |
|---|---|---|
| on main | another branch, or HEAD detached | `git switch main` |
| clean working tree | `git status --porcelain` lists anything, untracked files included | commit or stash |
| HEAD is origin/main | they differ, or there is no `origin/main` (read locally; nothing is fetched) | `git pull` / `git fetch origin main` |
| capture-agent checks passed on HEAD | `macos-capture-agent-tests` or `macos-capture-agent-e2e`, the release gate's capture-agent checks, failed, was cancelled, is still running or never ran | wait for CI if running; re-run CI or check the job name if it never ran; else fix and re-run |
| stable backend at HEAD or newer | there is no stable install, or `current` is not HEAD and is a version older than HEAD among `main`'s newest 20 commits (the release gate's walk, never local ancestry), or HEAD is not among them | `computer-history install` / `update` / `git pull` |

Every unmet condition is listed with its fix on stderr, and the exit code is
1; GitHub out of reach refuses too. `--force` exits 0 and lists what it
skipped. Real output through the CLI with the test suite's fake host adapter:

```
$ .venv/bin/computer-history check-agent-install
Profile dev (branch main at 572c48b), stable install .../ComputerHistory
Agent install refused: 3 unmet conditions for HEAD 572c48b (pass --force to install anyway)
  clean working tree: the working tree has uncommitted changes; commit or stash them
  capture-agent checks passed on HEAD: macos-capture-agent-e2e running; wait for CI to finish on it
  stable backend at HEAD or newer: the stable backend is version 5e26ac9, older than HEAD 572c48b; move it forward first: computer-history update
```

With every condition met it prints `Agent install allowed: every condition
holds for HEAD 572c48b` and exits 0.

## install-agent — putting the hand-built capture agent in place

```bash
.venv/bin/computer-history install-agent capture-agent/.build/ComputerHistoryAgent.app
```

The capture agent's install script runs this once the guard allows it and the
build is done. It is the same host adapter call `update` swaps the agent with,
running the build's own `Contents/Resources/install-app.sh` without its Screen
Recording request (the install script asks after): it unregisters the
installed agent, copies the build to `~/Applications/ComputerHistoryAgent.app`,
registers it and waits for launchd to show it running. An agent that does not
start is kickstarted, unregistered and registered again up to twice, each line
the script reports on stderr logged as a warning, a failed kickstart's error
included. It holds the install lock, so it never runs beside an `update`.
Illustrative output:

```
$ .venv/bin/computer-history install-agent capture-agent/.build/ComputerHistoryAgent.app
Profile dev (branch main at 572c48b), stable install .../ComputerHistory
Running from ~/Applications/ComputerHistoryAgent.app
```

An agent that never starts exits 1 with `install-agent failed: could not
install the capture agent from ... at ...: its install script exited 1: ...
The agent is registered but did not start. Check: launchctl print
gui/501/io.github.thewisepup.computer-history.agent`. Passing the installed
app itself is refused before anything changes.

## backup and restore — the daily backup and putting one back

```bash
computer-history backup                    # today's backup, unless it is taken already
computer-history restore 2026-11-19        # put that day's backup in the database's place
computer-history restore <backup file>     # anything not written YYYY-MM-DD is a file path
```

`backup` copies the database with SQLite's online backup (the backend keeps
writing) into `backups/daily/history-<day>.db` beside it, keeps the copy only
if it passes `PRAGMA integrity_check`, and removes the days past the newest
seven. Only the database is backed up, never the spool or the screenshots. The
stable install runs it at 03:00 and at login.

`restore` sets the current database aside in `backups/set-aside/` (never
deleted) and copies the backup in. On the live database it first stops the
backend, the watchdog and the daily backup, and starts them again after. It
refuses while anything else has the database open, such as an `ingest
--watch` in a terminal. To undo a wrong restore, restore the set-aside file by
path. Spool records ingested after the backup was taken are only in the
set-aside copy, since spool files are deleted once stored.

Real output through the CLI with the test suite's fake host adapter:

```
$ computer-history backup
Profile stable (version 572c48b), database .../ComputerHistory/history.db
Backed up .../ComputerHistory/history.db
  copied to .../ComputerHistory/backups/daily/history-2026-11-20.db
  schema v5, 92.0 KB, integrity ok
$ computer-history restore 2026-11-19
Profile stable (version 572c48b), database .../ComputerHistory/history.db
Restored the daily backup of 2026-11-19 into .../ComputerHistory/history.db
  from          .../ComputerHistory/backups/daily/history-2026-11-19.db
  set aside     .../ComputerHistory/backups/set-aside/history-2026-11-20T183735.db (never deleted)
  backend       io.github.thewisepup.computer-history.ingest stopped, then started again
  classify      io.github.thewisepup.computer-history.classify stopped, then started again
  watchdog      io.github.thewisepup.computer-history.watchdog stopped, then started again
  backup        io.github.thewisepup.computer-history.backup stopped, then started again
$ computer-history restore 2026-01-02
Profile stable (version 572c48b), database .../ComputerHistory/history.db
restore failed: no daily backup of 2026-01-02; the kept ones are 2026-11-19, 2026-11-20 (nothing was changed)
```

## watchdog — is anything silent?

```bash
computer-history watchdog                       # what the watchdog LaunchAgent runs every minute
.venv/bin/computer-history watchdog --db-path /tmp/scratch/history.db --aw-url http://127.0.0.1:5666/api/0
```

One run checks the capture agent, ActivityWatch and the backend, posts a
macOS notification for each problem (at most once an hour each) and once when
it clears, reopens ActivityWatch when it is down (at most three times an
hour), saves its findings to `watchdog.json` beside the database, and exits 0.
The capture agent and the backend are problems only while aw-afk shows you
active; after a sleep, silence counts from the first run after waking.
`docs/DESIGN.md` §8.6 has the rules.

Each is silent after 5 minutes unless the agent's config file beside the
database (`agent-config.json`) says otherwise; values run from 1 to 1440, and a
bad one falls back to 5 and is shown as a `config problem:` line:

```json
{"watchdog": {"capture_agent_minutes": 10, "activitywatch_minutes": 5, "backend_minutes": 15}}
```

Real output through the CLI with the test suite's fake host adapter and fake
ActivityWatch, the capture agent stopping after minute 2:

```
$ computer-history watchdog          # minute 8
Profile stable (version bbbbbbb), database ~/Library/Application Support/ComputerHistory/history.db
Watchdog (silent after: capture agent 5m, ActivityWatch 5m, backend 5m)
  capture agent  PROBLEM: silent while you were active, last seen 2026-11-17 02:02 (6m ago)
  ActivityWatch  ok: recording, last seen 2026-11-17 02:08 (0s ago)
  backend        ok: recording, last seen 2026-11-17 02:08 (0s ago)
  notified: The capture agent has recorded nothing for over 5 min while you were active.
```

A run that finds another still holding `.watchdog.lock` exits 0 without a
word past the profile line.

## ingest — the everyday command

```bash
computer-history ingest            # one poll: catch up from where the last one stopped
computer-history ingest --watch    # poll every 60s until Ctrl-C
```

```
Profile stable (version 1a2b3c4), database .../ComputerHistory/history.db
Ingested from http://127.0.0.1:5600/api/0 and .../ComputerHistory/spool into .../ComputerHistory/history.db
  aw-afk     inserted      5  skipped      0  held back   1
  aw-web     inserted     62  skipped      1  held back   0
  aw-window  inserted    271  skipped      1  held back   1
  ax-text    inserted    412  skipped      0  held back   0  rejected 1
  screenshot inserted    410  skipped      0  held back   0
```

`inserted` is new rows, `skipped` is rows already stored (re-reads are
harmless), `held back` is ActivityWatch events still growing, which land on a
later poll, and `rejected` is spool lines that are not usable records. A spool
file is deleted once both its streams stored it; one with an unusable line is
moved into `spool/unreadable/` instead. One source failing (ActivityWatch
down, say) doesn't stop the other: its rows are stored and the run exits 1.

`--watch` is the long-running collector. It survives ActivityWatch outages and
locked databases, writes one record per cycle to stderr and to the JSON log,
and after every cycle rewrites `ingest-health.json` beside the database, which
`status`, the watchdog and `update` read. After 5 failed cycles in a row it
posts a notification (`ingest failing for 5 cycles. Run \`computer-history
status\`.`), at most hourly, and `ingest recovered.` once a cycle succeeds;
`COMPUTER_HISTORY_NOTIFY=0` turns notifications off. Real output from a run
where another connection held the database locked for two cycles:

```
2026-12-01 15:44:44 INFO    sources.cycle_report  cycle ok: aw-afk +0 (1 dup, 1 held); aw-web +0 (0 dup, 0 held); aw-window +0 (3 dup, 1 held); ax-text +0 (0 dup, 0 held); screenshot +0 (0 dup, 0 held)  duration_ms=12
2026-12-01 15:45:49 ERROR   sources.cycle_report  cycle failed: ingest failed on aw-afk: database error: database is locked  duration_ms=5199 retry_s=55 streak=1  exc="sqlite3.OperationalError: database is locked"
2026-12-01 15:46:49 ERROR   sources.cycle_report  cycle failed: ingest failed on aw-afk: database error: database is locked  duration_ms=5218 retry_s=55 streak=2
2026-12-01 15:47:44 INFO    sources.cycle_report  cycle ok: aw-afk +0 (1 dup, 1 held); aw-web +0 (0 dup, 0 held); aw-window +0 (3 dup, 1 held); ax-text +0 (0 dup, 0 held); screenshot +0 (0 dup, 0 held)  duration_ms=14
2026-12-01 15:47:44 INFO    sources.cycle_report  ingest recovered  failed_cycles=2 failing_since=2026-12-01T23:45:44.563538+00:00
```

Any other database error (a missing table, a full disk) stops `--watch`
with that error rather than retrying.

While `update` holds spool deletion (`spool-deletion-held` beside the
database), every ingest keeps the spool files it stores, and a one-shot run
ends with `spool files kept: ...`.

## status — is everything healthy?

```bash
computer-history status
computer-history status --spool-path /tmp/spool   # or $COMPUTER_HISTORY_SPOOL
computer-history status --json                     # the same report as one JSON object
```

```
Database:      .../ComputerHistory/history.db (5.2 MB, schema v5)
ActivityWatch: http://127.0.0.1:5600/api/0 (sources: aw-afk, aw-web, aw-window)
Ingest:        ok, last cycle 2026-11-18 10:10 (20s ago)

Watchdog checks (run now, nothing notified):
  capture agent  ok: recording, last seen 2026-11-18 10:10 (12s ago)
  ActivityWatch  ok: recording, last seen 2026-11-18 10:10 (5s ago)
  backend        ok: recording, last seen 2026-11-18 10:10 (20s ago)

Sources:
  aw-window     3,451 observations  latest end 2026-11-18 10:10  settled until 2026-11-18 10:10 (5s behind now)
  ax-text         812 observations  latest end 2026-11-18 10:09  settled until 2026-11-18 10:09 (1m 10s behind now)
  ...
Coverage gaps (unobserved: nothing recorded) of 5m or more ...
  warning: no aw-web coverage from 2026-11-17 10:45 to 2026-11-17 12:25 (1h 39m)
  ax-text from 2026-11-17 10:09 to 2026-11-18 10:09 (unobserved: aw-afk shows you active, no record within 1m, not paused or asleep):
  warning: no ax-text coverage from 2026-11-18 08:02 to 2026-11-18 08:40 (38m), while you were active
  warning: no ax-text coverage from 2026-11-18 09:15 to 2026-11-18 09:27 (12m), cannot be judged: no aw-afk data
  screenshot: not checked (coverage is judged from ax-text records)

Capture agent:
  last capture  2026-11-18 10:09 (40s ago)
  spool         2 finished files waiting (oldest 1m 30s), 0 in unreadable/  (.../ComputerHistory/spool)
  today         812 captures stored, 14 excluded, 3 cut off, 1 timed out, 2 slept, 2 woke
  paused        no
  app agreement 1,602 of 1,615 captures match aw-window (13 differ, 41 without aw-window data)
                5 x Discord -> Google Chrome
                3 x Google Chrome -> Discord
                2 x Zoom -> Discord

Screenshots:
  last kept     2026-11-18 10:09 (45s ago), Cursor, screenshots/2026-11-18/6f1c2a52-8d0e-4b7a-9c3e-1a2b3c4d5e11.jpg
  today         402 kept, 377 duplicate, 6 secure-field, 0 no-permission, 1 failed
  all stored    6,904 kept, 7,311 duplicate, 85 secure-field, 12 no-permission, 9 failed
  disk          1.1 GB in total, 71.2 MB today (from kept records)

Rows:
  ...

Classification:
  off: no API key, run `classifier set-key`
  work types    none yet, suggestions after a few hours of activity
  spend         $0.00 today of $2.00, $0.00 this month of $20.00

Backups:
  latest        2026-11-20, taken 2026-11-20 08:14 (11h 13m ago), 18.8 MB
  daily         7 kept (the newest 7), oldest 2026-11-14
  pre-update    1 kept, newest taken 2026-11-19 16:02
  integrity     each passed SQLite's integrity check before it was kept
  folder        .../ComputerHistory/backups

Stable install:
  this run      stable
  current       572c48b, installed 2026-11-20 17:22 (2h 5m ago)
  previous      1f2e3d4, installed 2026-11-19 16:02 (1d 3h ago)
  agent         built from 1f2e3d4, installed 2026-11-20 17:25 (2h 2m ago)
                fell back 572c48b -> 1f2e3d4, 2026-11-20 17:25 (2h 2m ago): the new capture agent recorded nothing in 120s while you were active
  last update   updated 1f2e3d4 -> 572c48b, 2026-11-20 17:22 (2h 5m ago)

Stable install's LaunchAgents:
  backend        loaded, running (pid 4242)  io.github.thewisepup.computer-history.ingest
  backup         loaded, not running  io.github.thewisepup.computer-history.backup
  watchdog       loaded, not running  io.github.thewisepup.computer-history.watchdog
  classify       loaded, not running  io.github.thewisepup.computer-history.classify
  activitywatch  loaded, not running  io.github.thewisepup.computer-history.activitywatch
  capture agent  loaded, running (pid 812)  io.github.thewisepup.computer-history.agent

Stable watchdog:
  last run       2026-11-20 19:27 (30s ago)
  capture agent  PROBLEM: silent while you were active, last seen 2026-11-20 19:21 (6m 30s ago), notified 30s ago
  ActivityWatch  ok: recording, last seen 2026-11-20 19:27 (30s ago)
  backend        ok: recording, last seen 2026-11-20 19:27 (30s ago)
```

Read-only: it never creates, migrates or writes, never changes the spool, and
never notifies. Everything down to `Backups:` is the given database's own, and
`Classification:` checks this profile's Keychain entry for the OpenRouter key
without reading the key, shows where classification stands (with a `held`
line while the startup gate holds runs after a start or wake: until when, and
whether for the spool to drain or ActivityWatch to answer) and what it spent
against its spend cap (see `classify` below), and counts the active work
types, or nudges toward adding some while there are none and toward
suggestions once too much of the last week fits none. The
three `Stable` sections describe the stable install whichever profile runs.
`Watchdog checks` are the watchdog's findings, judged now by its thresholds,
in the same words as `Stable watchdog`. Gaps are unobserved time, never assumed
idle; where aw-afk has no data the stretch *cannot be judged*.
`docs/DESIGN.md` §8.7 has how each line is judged. While ingest
cycles fail, status opens with a banner (real output, two cycles into a
database another connection held locked; the capture agent had sent nothing):

```
!! ingest is FAILING since 2026-12-01 15:45 (2 cycles): aw-afk: database is locked

Database:      .../history.db (96.0 KB + 4.1 KB WAL, schema v5)
ActivityWatch: http://127.0.0.1:54054/api/0 (sources: aw-afk, aw-web, aw-window)
Ingest:        FAILING since 2026-12-01 15:45 (2 cycles), last cycle 2026-12-01 15:46 (8s ago)
  last success  2026-12-01 15:44 (2m 8s ago)

Watchdog checks (run now, nothing notified):
  capture agent  cannot tell: nothing recorded yet
  ActivityWatch  ok: recording, last seen 2026-12-01 15:46 (0s ahead of now)
  backend        FAILING: running, but its cycles fail (ingest alerts on that), last seen 2026-12-01 15:46 (8s ago) (aw-afk: database is locked)
```

When the stored signals were projected before this code's scrubber (older
signals may still hold API keys, tokens and passwords), the database section
says so and names the fix:

```
Database:      .../history.db (5.2 MB, schema v7)
ActivityWatch: http://127.0.0.1:5600/api/0 (sources: aw-afk, aw-web, aw-window)
Ingest:        ok, last cycle 2026-12-02 10:10 (20s ago)
  note: signals were projected with projection v0, before this code's v1, and may still hold secrets; run `computer-history rebuild-signals`
```

Before the agent has stored anything, or with no screenshot records, its
section is one line:

```
Capture agent: has not reported yet (no ax-text records stored)
  spool         3 finished files waiting (oldest 2m 30s), 0 in unreadable/  (.../ComputerHistory/spool)
Screenshots: none stored yet (no screenshot records)
```

`status --json` prints the same report as one JSON object on stdout (the
profile line moves to stderr), with the same exit code. Times are UTC ISO
8601, sizes and durations raw numbers, enum values lowercase names
(`ok`/`problem`/`failing`/`unknown`), and every coverage gap carries `"state":
"unobserved"`. Sections the database cannot answer yet (`sources`,
`coverage_gaps`, `capture_agent`, `screenshots`, `rows`, `signals_projection`)
are `null`, and a
database not created yet reads `"state": "missing", "created": false`. Real
output on a `dev build-db` day dataset with ActivityWatch down, trimmed to
one entry per list:

```bash
computer-history status --db-path /tmp/dev/history.db --aw-url http://127.0.0.1:1/api/0 --json
```

```json
{
  "generated_at": "2026-11-26T21:33:32.899417+00:00",
  "database": {
    "path": "/tmp/dev/history.db",
    "state": "ready",
    "created": true,
    "size_bytes": 20090880,
    "wal_bytes": 0,
    "schema_version": 5,
    "supported_schema_version": 5,
    "error": null
  },
  "activitywatch": {"url": "http://127.0.0.1:1/api/0", "reachable": false, "sources": null},
  "watchdog_checks": [
    {
      "check": "activitywatch",
      "state": "unknown",
      "reason": "unreachable",
      "last_seen": "2026-11-26T21:33:32.899417+00:00",
      "detail": "ActivityWatch unreachable at http://127.0.0.1:1/api/0: <urlopen error [Errno 61] Connection refused>",
      "notified_at": null
    }
  ],
  "sources": [
    {
      "source": "aw-web",
      "observations": 1122,
      "earliest_started_at": "2026-01-05T16:47:55.918000+00:00",
      "latest_ended_at": "2026-01-06T01:17:26.337000+00:00",
      "settled_until": "2026-01-06T08:03:00+00:00",
      "advanced_at": "2026-01-06T08:03:00+00:00"
    }
  ],
  "coverage_gaps": {
    "min_gap_seconds": 300,
    "window_seconds": 86400.0,
    "sources": [
      {
        "source": "aw-web",
        "span": {"start": "2026-01-05T16:47:55.918000+00:00", "end": "2026-01-06T08:03:00+00:00"},
        "checkable": true,
        "gaps": [
          {
            "state": "unobserved",
            "start": "2026-01-05T17:29:15.084000+00:00",
            "end": "2026-01-05T17:34:44.558000+00:00",
            "seconds": 329.474
          }
        ]
      }
    ]
  },
  "capture_agent": {"reported": true, "spool": {"waiting": 0, "...": "..."}, "...": "..."},
  "screenshots": {"reported": true, "...": "..."},
  "rows": {"observations": 6564, "signals": 6515, "...": "..."},
  "signals_projection": {"stored": 1, "code": 1, "current": true},
  "backups": {"overdue": true, "daily": [], "pre_update": [], "...": "..."},
  "stable_install": {"this_run": "dev", "...": "..."},
  "launch_agents": {"error": null, "agents": ["..."]},
  "stable_watchdog": {"last_run": "...", "findings": ["..."], "stopped": false, "...": "..."}
}
```

## backfill — one-time history import

```bash
computer-history backfill --dry-run           # show the plan, write nothing
computer-history backfill                     # run it
computer-history backfill --start 2026-11-01  # override where it starts
computer-history backfill --end 2026-11-10    # stop early (never past the settled-until time or now)
```

```
Backfilling http://127.0.0.1:5600/api/0 into .../history.db (7d chunks)
  aw-window (1 bucket): [2026-11-12 00:00, 2026-11-18 10:10) up to its settled-until time 2026-11-18 10:10, 1 chunk
  ...
  aw-window done in 2s: inserted 3,451, skipped 0, held back 1
  progress set: settled until 2026-11-18 10:05; `computer-history ingest` continues from there without re-reading history
```

Imports existing ActivityWatch history in 7-day chunks, oldest first, one
commit each. Safe to re-run; an interrupted run resumes by re-running. A
source with no ingest progress gets it in the last chunk's commit (only if the
range covers all its history); existing progress is never moved.

## rebuild-signals — regenerate the derived layer

```bash
computer-history rebuild-signals
computer-history rebuild-signals --allow-shrink   # a mapping change drops rows on purpose
```

```
Rebuilt signals in .../history.db from stored observations
  signals before        5,960
  signals after         5,960
  skipped                   0  (malformed payloads)
  projection               v1  (secrets scrubbed)
```

Wipes `signals` and re-projects every stored observation through its source
adapter's projector, which also strips invisible characters and replaces
secrets with typed markers such as `[secret:github-pat]`; observations keep the
original. It records the projection version, so `status` stops saying to run
it. Needed after changing how signals are projected, and once after updating
to a version whose projection is newer. It
aborts and rolls back when too many rows fail to project, when the result
would shrink suspiciously, or when observations come from a source this
version has no adapter for:

```
rebuild-signals aborted: no source adapter projects 'screenshot', the source of 12 stored observations (first id: 7); rolled back, signals unchanged
  this computer-history has no adapter for that source; rebuild with the version that ingested it
```

## dev build-db — a database of synthetic history

```bash
computer-history dev build-db --persona developer --scenario typical --tier day --seed 1 --out /tmp/dev
computer-history status --db-path /tmp/dev/history.db   # its spool, /tmp/dev/spool, stays empty
```

```
Dataset persona=developer, scenario=typical, tier=day, seed=1, start=2026-01-05, timezone=America/Los_Angeles, heavy=1.0
  built: ~/Library/Caches/ComputerHistory/datasets/10bce6bc128a58ec4edeae79cdaa3244
  database   /tmp/dev/history.db
  manifest   /tmp/dev/manifest.json
  rendered-spool/ /tmp/dev/rendered-spool
  0 windows replayed from a recording, 94 answered from the answer key
```

Builds a synthetic dataset through the real backfill and poll, or reuses the
one in the dataset cache (`reused from the cache`), and copies it into
`--out`: the database, the manifest of true answers and the rendered source
files. The build also classifies the dataset through a fake model that
replays each window's reply from the dataset's recording (`dev
record-replies`), whatever the prompt says, and answers the windows it lacks
from the dataset's answer key. `--persona`, `--scenario`,
`--tier` and `--seed` are required; `--start`, `--timezone` and `--heavy` (a
heavier user, `--heavy 3` for another factor) are optional. The same inputs
always give the same observations, signals, window outcomes and blocks; run
and call timings differ between builds.

It refuses, with exit code 1, to write into a live folder (after resolving
symlinks and ignoring case), and an `--out` that already holds a file it would
write (`... already holds history.db, manifest.json; pass --force to replace
them`). The cache is `$COMPUTER_HISTORY_DATASET_CACHE`, else
`~/Library/Caches/ComputerHistory/datasets/` on macOS (`$XDG_CACHE_HOME`, or
`~/.cache`, then `computer-history/datasets/` elsewhere), shared by every
worktree and
keyed by the inputs, the code and the dataset's recording, so any change to
ingest rebuilds it. Delete it at any time.

## dev record-replies — a real model's labels for a dataset

```bash
computer-history dev eval set-key   # once: the eval's own OpenRouter key pays for it
computer-history dev record-replies --persona developer --scenario typical --tier day --seed 1
computer-history dev record-replies --persona developer --scenario typical --tier day --seed 1 --model openai/gpt-5.4-mini
```

Illustrative output:

```
Recorded 92 of 94 windows of developer-typical-day-seed1 from openai/gpt-oss-120b ($0.0214)
  recording  computer_history/synthetic/recordings/developer-typical-day-seed1.json
  project    87% (80 of 92) match the answer key
  work type  78% (72 of 92) match the answer key
  2 windows got no valid label and stay on the answer key
```

Builds the dataset in a scratch folder with the model answering every
classification call (a few cents, paid from the eval's key, never the
classifier's), and writes every valid label it gave to
`computer_history/synthetic/recordings/<dataset>.json`, keyed by window start
and replacing any earlier recording; commit that file. `--model` defaults to
the classifier's model; `--start`, `--timezone` and `--heavy` pick the dataset
as in `dev build-db`. From then on `dev build-db` and the tests replay the
recording, and a test fails once too many of the dataset's windows have no
recorded reply, naming this command to rerun.

With no eval key it fails before any call, says to run `dev eval set-key`
and exits 1. When no reply holds a
valid label it writes nothing and fails with `... nothing was recorded`.

## dev snapshot — the live database, copied into dev

```bash
computer-history dev snapshot           # into the dev folder's history.db
computer-history dev snapshot --force   # replace the copy already there
computer-history status                 # dev now reads the copy
```

```
$ computer-history dev snapshot
Profile dev (branch 104-dev-snapshot at f3eb7a0), database ~/Library/Application Support/ComputerHistory-dev/history.db
Snapshot of the live database ~/Library/Application Support/ComputerHistory/history.db
  copied to ~/Library/Application Support/ComputerHistory-dev/history.db
  schema v5, 153.5 MB, integrity ok
$ computer-history dev snapshot
Profile dev (branch 104-dev-snapshot at f3eb7a0), database ~/Library/Application Support/ComputerHistory-dev/history.db
dev snapshot refused: ~/Library/Application Support/ComputerHistory-dev already holds history.db; pass --force to replace it
```

The one sanctioned read of live data from dev. It copies only `history.db` in
the live folder, read-only through SQLite's online backup (the stable backend
keeps ingesting), checks the copy's integrity and puts it in dev's database
(`$COMPUTER_HISTORY_DB` or `--db-path` names the target, never the source).
The target is refused inside the live folder from any profile. `--force`
refuses while another process has the target open. It copies the database
only, so screenshot paths in the copy point at files dev doesn't have, and it
never migrates: `ingest` does.

## dev eval — scoring models on labelled windows

```bash
computer-history dev eval set-key        # the eval's own OpenRouter key, typing hidden
computer-history dev eval run --model openai/gpt-oss-120b --model anthropic/claude-haiku-5.5
computer-history dev eval run --model openai/gpt-oss-120b \
  --windows ~/Library/Application\ Support/ComputerHistory-dev/eval/real.json --windows synthetic \
  --text-budget 4000 --reasoning medium
computer-history dev eval draw --day 2026-11-24 --day 2026-11-25 --day 2026-11-26 --hide Garden
computer-history dev eval review         # the labelling page on http://127.0.0.1:8742/
```

```
$ computer-history dev eval run --model anthropic/claude-haiku-5.5 --model openai/gpt-oss-120b --model mistralai/mistral-small-3.2 --model typesafe/jev-1.14
Profile dev (branch 297-eval-harness at 1a2b3c4)
Eval of 4 models on 100 windows from 1 file (text budget 2000 tokens, reasoning low)
  anthropic/claude-haiku-5.5: 20 calls, 100 of 100 windows labelled, $0.0800
  ...
Ranked on 100 synthetic windows
model                           project work type none fits calibration flagged valid p90     reasoning cost     $/month  verdict
anthropic/claude-haiku-5.5      97%     100%      100%      0.022       100%    100%  13.9s   -         $0.0800  $5.18    pass
openai/gpt-oss-120b             91%     100%      100%      0.034       100%    100%  8.6s    412       $0.0180  $1.17    pass
typesafe/jev-1.14               90%     100%      100%      0.045       0%      100%  7.2s    -         $0.0040  $0.26    pass
mistralai/mistral-small-3.2     64%     70%       50%       0.214       0%      96%   17.2s   -         $0.0200  $1.30    fails valid output, domain floor
Domain floor (synthetic project accuracy, at least 70%):
  anthropic/claude-haiku-5.5: design 100%  operations 96%  research 96%  sales 96%
  ...
Jev (typesafe/jev-1.14) against anthropic/claude-haiku-5.5: drop: project accuracy more than 3% below anthropic/claude-haiku-5.5's; calibration worse than anthropic/claude-haiku-5.5's
Answers and scores: ~/Library/Application Support/ComputerHistory-dev/eval/runs/20261202T180000Z.json
```

(illustrative: made with fake models)

`run` sends every labelled window to each `--model` (an OpenRouter id)
through the classifier's own batches, digest, prompt, client and reply
validation, one call at a time, with the routing every classifier call
carries. `--text-budget` (`0` sends titles and URLs only) and `--reasoning`
are inputs of the run, so the budget comparison is one run per budget on the
same windows; `--help` shows their defaults. `--windows` takes a
labelled-window file, or `synthetic` for the committed synthetic windows
(`computer_history/model_eval/synthetic_windows.json`); repeat it for
several, default the synthetic ones.

Real windows decide the ranking when any are given; otherwise the synthetic
ones do. Synthetic windows set the per-domain floor, shown as `not checked`
when none are given. Models that pass every gate come first. The gates, the
floor, the ranking order, Jev's keep-or-drop test and the monthly projection
are in `computer_history/model_eval/scores.py`. The columns:

| Column | Means |
|---|---|
| project | the labelled project picked; for a window labelled none, `none`; for a hidden project, `new` or `none`; a window with no valid label counts wrong |
| work type | the labelled work type, none included |
| none fits | the share of hidden-project windows answered `new` or `none` |
| calibration | mean of (confidence - right)², lower is better |
| flagged | the share of wrong projects given confidence under the classifier's threshold, which it leaves Unassigned |
| valid | windows with a valid label, out of every window sent |
| reasoning | reasoning tokens reported per call, `-` when the model reports none |
| $/month | reported cost per priced window, projected over a month of windows |

Each model's answers (pick, work type, confidence, summary, tags, or why a
window has none), each call's latency, tokens and cost, and the scores go to a
new file in `ComputerHistory-dev/eval/runs/`, rewritten after every model, so
a run stopped with Ctrl-C keeps the models it finished.

A labelled-window file holds sets of windows, each from one kind of work with
its own projects, hidden projects (left out of every list a model sees) and
work types. One window, as the digest reads it:

```json
{"start": "2026-11-20T17:00:00Z", "attended_seconds": 290, "afk_seconds": 0, "unobserved_seconds": 10,
 "apps": [{"app": "Code", "seconds": 290, "titles": [["thesis.tex", 290]], "urls": []}],
 "texts": [{"app": "Code", "kind": "window", "text": "Chapter 3"}],
 "label": {"project": "Thesis", "work_type": "coding"}, "note": "what makes it hard"}
```

The file opens with `"kind": "labelled-windows", "format": 1` and a `"source"`
of `real` or `synthetic`. A real one is read only from
`~/Library/Application Support/ComputerHistory-dev/eval/`, never committed:

```
$ computer-history dev eval run --model openai/gpt-oss-120b --windows ~/Desktop/real.json
Profile dev (branch 297-eval-harness at 1a2b3c4)
dev eval failed: ~/Desktop/real.json holds real labelled windows, which are read only from ~/Library/Application Support/ComputerHistory-dev/eval
```

Calls are paid from the eval's own key (`ComputerHistory-dev eval OpenRouter
API key` in the Keychain, set by `set-key`), never the classifier's, and
outside the classifier's spend cap; give that key its own small limit on
OpenRouter. Without it, `run` fails before any call, saying `no eval API key`.

### draw and review: labelling real windows

`draw` picks `--windows` (default 100) of the given local days' windows that
need a model call, at random from the dev database (`--db-path`, never one in
the live folder), with its projects and work types. Opus 5.5 pre-labels them
over the eval's key, about one in twenty pre-labels is swapped for a wrong one
on purpose (a planted check), and they are saved as the label queue.
`--hide` names a project every model in the eval is not shown. `--seed`
(default 0) fixes the draw and the plants; `--force` replaces a saved label
queue and drops its labels.

```
$ computer-history dev eval draw --day 2026-11-17
Profile dev (branch 298-eval-review-page at 1a2b3c4), database ~/Library/Application Support/ComputerHistory-dev/history.db
Drew 6 windows from 1 day; anthropic/claude-opus-5.5 pre-labelled 6 in 1 call for $0.0010
Planted 1 wrong pre-labels. Label queue: ~/Library/Application Support/ComputerHistory-dev/eval/review/label.json
Label them with: computer-history dev eval review
```

(illustrative: made with a fake model)

`review` serves a page on 127.0.0.1 only, for dev's eval folder only (the
stable install refuses it). Its three queues are the drawn real windows to
label, the synthetic windows to audit (ok, wrong label, unrealistic, gives it
away) and, from the newest eval run, the windows its finalists (up to three
that passed every gate, or each `--finalist`; `--results` picks another run's
results file) answered differently. `--port` moves it off 8742. Every key
is saved to `eval/review/`, a restart resumes where it stopped, and every
accepted real label is rewritten into `eval/real_windows.json`, the file
`run --windows` reads (a planted suggestion accepted unchanged is left out). Each sitting at least a day after the last mixes up to
ten labelled windows back in to label again.

```
$ computer-history dev eval review
Profile dev (branch 298-eval-review-page at 1a2b3c4)
compare queue: no eval run yet: run computer-history dev eval run
Mixed 10 labelled windows back into the label queue to re-check
Labels are saved to ~/Library/Application Support/ComputerHistory-dev/eval/real_windows.json
Review page: http://127.0.0.1:8742/ (Ctrl-C stops it)
```

The keys are listed on the page and in `computer_history/review_page/keymap.py`;
every button works with the mouse too. When a queue ends, its report gives each sitting's planted checks
caught (more than one missed asks for that sitting's windows to be checked
again) and how often re-shown windows got a different label (over 10% says
the definitions are fuzzy).

## classifier set-key — the OpenRouter API key

```bash
computer-history classifier set-key   # asks for the key; typing is hidden
computer-history status               # Classification: api key set
```

```
$ computer-history classifier set-key
Profile dev (branch 281-model-client-seam at 1a2b3c4)
OpenRouter API key (typing is hidden):
Stored the OpenRouter API key in the Keychain entry "ComputerHistory-dev OpenRouter API key".
$ computer-history classifier set-key
Profile dev (branch 281-model-client-seam at 1a2b3c4)
OpenRouter API key (typing is hidden):
classifier set-key failed: no key given, nothing stored
```

The key goes into the login Keychain, never a file, the database or a log:
dev's entry is `ComputerHistory-dev OpenRouter API key`, stable's
`ComputerHistory OpenRouter API key`, so each profile can carry its own key
and spending limit. Running it again replaces the key. With no key,
classification is off and `status` says so.

## classify — label settled time

```bash
computer-history classify --once                          # one run over every settled window not yet decided
computer-history classify --spool-path /tmp/spool --once  # with another spool folder
```

```
$ computer-history classify --once
Profile dev (branch 282-classify-tracer at 1a2b3c4)
Classified 5 windows from 2026-11-17 10:00 to 2026-11-17 10:25 (run 1): 3 labelled, 2 afk
  1 model call, 20000 input and 300 output tokens, $0.0004
  1 block rebuilt
$ computer-history classify --once
Profile dev (branch 282-classify-tracer at 1a2b3c4)
Nothing to classify: every settled window from 2026-11-17 10:00 to 2026-11-17 10:25 is decided.
```

When ActivityWatch has stopped reporting for two hours awake, or the capture
agent is dead, a run labels the windows anyway and says which streams they were
decided without; once that stream's late data arrives, the next run takes
those windows again (real output from the tests, fake model):

```
$ computer-history classify --once
Profile dev (branch 288-window-selection at 1a2b3c4)
Classified 6 windows from 2026-11-18 03:30 to 2026-11-18 04:00 (run 1): 3 labelled, 3 unobserved
  decided without aw-afk (4), aw-web (4), aw-window (4)
  1 model call, 20000 input and 300 output tokens, $0.0004
  1 block rebuilt
$ computer-history classify --once
Profile dev (branch 288-window-selection at 1a2b3c4)
Classified 4 windows from 2026-11-18 03:30 to 2026-11-18 04:00 (run 2): 2 labelled, 2 afk
  4 windows taken again for late data
  1 model call, 20000 input and 300 output tokens, $0.0004
  2 blocks rebuilt
```

Right after a [start or wake](../../GLOSSARY.md), the [startup
gate](../../GLOSSARY.md) holds runs back and each run says what it waits for
(real output from the tests, fake model):

```
$ computer-history classify --once
Profile dev (branch 289-startup-gate-awake-clocks at 1a2b3c4)
Waiting for the startup gate after the start or wake at 2026-11-18 03:55, so no model call before 2026-11-18 04:25 at the latest:
  ActivityWatch has not answered since the start or wake
```

The model may propose a project (GLOSSARY: Proposal). The run prints how
many it stored as `proposed` and how many it refused, whose windows stay
Unassigned; the log names refused proposals by window, never by their text.
A `new` with no name at confidence 0.5 or above is a bad label, and its window is failed.
Real output (fake model) of a run whose fourth new name was refused:

```
$ computer-history classify --once
Profile dev (branch proposal-followups at 1a2b3c4)
Classified 13 windows from 2026-11-17 10:00 to 2026-11-17 11:05 (run 1): 7 labelled, 6 unobserved
  2 model calls, 40000 input and 600 output tokens, $0.0008
  7 blocks rebuilt
  3 projects proposed, 1 proposal refused, left Unassigned
```

A window the model doesn't label is recorded `failed` and retried by later runs, as
[window attempt](../../GLOSSARY.md) describes; no guessed label is written:

```
$ computer-history classify --once
Profile dev (branch 285-retries-failed-windows at 1a2b3c4)
Classified 2 windows from 2026-11-17 10:00 to 2026-11-17 10:10 (run 1): 1 labelled, 1 failed
  4 model calls, 80000 input and 1200 output tokens, $0.0016
  1 block rebuilt
```

When every call for a batch times out, OpenRouter is taken to be down: the run ends and
spends no window's attempt:

```
$ computer-history classify --once
Profile dev (branch 285-retries-failed-windows at 1a2b3c4)
classify failed: a model call failed (ModelTimeout); 0 of 2 windows decided, the rest left for the next run
```

Without an API key it refuses:

```
$ computer-history classify --once
Profile dev (branch 282-classify-tracer at 1a2b3c4)
classify failed: no API key, run `classifier set-key`
```

The stable install runs `classify --once` from its own LaunchAgent every hour
and at login; launchd fires an hour missed asleep on wake, and a crash or hang
in it never stops ingest. One run at a time: a run holds a lock file
(`.classify.lock`) beside the database, a second one waits up to a minute for
it and then gives up, and the OS lets the lock go when a run dies. Real output
(fake host adapter):

```
$ computer-history classify --once
Profile dev (branch 291-classify-launch-agent at 08f69e7), database .../history.db
classify failed: a classification run is already going
```

Runs keep their own failure streak in `classify-health.json` beside the
database: a run where no model call brought back a reply counts as failed, and
the third in a row notifies "classification failing for 3 runs" (again at
most daily). `status` then shows (real output, fake model timing out, two
[failed windows](../../GLOSSARY.md) written with no attempts left):

```
Classification:
  api key       set (Keychain entry "ComputerHistory-dev OpenRouter API key")
  last run      2026-11-18 06:00 (0s ago): failed (ModelTimeout), 0 windows, $0.0000
  classified    up to 2026-11-17 10:10, 6 windows (30m) still to do
  failed        2 windows failed after 3 attempts (oldest 2026-11-16 10:35), see `computer-history classify inspect --window <time>`
  FAILING       3 runs in a row since 2026-11-18 04:00: ClassifyFailed: a model call failed (ModelTimeout); 0 of 6 windows decided, the rest left for the next run
  work types    none yet, suggestions after a few hours of activity
```

`classified` is where settled time stops being decided: every window before
it has a ledger row, and the backlog counts the settled windows still to do.
`failed` lists only windows with no attempts left; until failed windows are
retried, a failed window stays at its first attempt and isn't listed.

Each model call keeps a row in the [call audit](../../GLOSSARY.md), and
`classify --once` prunes expired rows first, even when it then has nothing to
do or no key. The log carries only counts, ids, timings and error types,
never captured or reply text, and an answered or rejected call's records name
the run and the call (`classification_run=2 call=2`), the ids `classify
inspect` and `classify runs` show.

A run stops making calls at the spend cap (`GLOSSARY.md`, Spend cap): it
keeps what it labelled, marks the windows that still needed a call `capped`,
and posts one notification per capped day or month. Real output through the
CLI with the test suite's fake model at $1.50 a call and a typo in the config
file, the second run an hour later:

```
$ computer-history classify --once
Profile dev (branch 290-spend-cap at 1a2b3c4)
Classified 16 windows from 2026-11-17 10:00 to 2026-11-17 11:20 (run 1): 6 labelled, 7 unobserved, 3 capped
  1 model call, 20000 input and 300 output tokens, $1.5000
  1 block rebuilt
  capped: the daily spend cap is reached until 2026-11-19 00:00; 3 windows left for then
  config problem: classifier.horizon_days must be a whole number from 1 to 365, using 14
$ computer-history classify --once
Profile dev (branch 290-spend-cap at 1a2b3c4)
Nothing to classify: every settled window from 2026-11-17 10:00 to 2026-11-17 11:20 is decided.
  capped: the daily spend cap is reached until 2026-11-19 00:00
  config problem: classifier.horizon_days must be a whole number from 1 to 365, using 14
```

The `classifier` section of the agent's config file beside the database
(`agent-config.json`, so dev and stable each have their own) can change the
caps, the horizon and `text_budget_tokens`, the tokens of captured text each
window's digest may carry; `computer_history/classify/settings.py` has the
defaults and ranges. A bad value falls back to its default and shows as a
`config problem:` line in `classify` and `status`:

```json
{"classifier": {"daily_cap_usd": 3, "horizon_days": 21, "text_budget_tokens": 4000}}
```

## classify inspect — why a window got its outcome

```bash
computer-history classify inspect --window 2026-11-17T10:07                 # local time
computer-history classify inspect --window 2026-11-17T18:05:00Z --show-prompt
```

It shows the window holding that time: its ledger row, the run that decided
it, and every kept call that asked about it, with the reply and errors. The
prompt holds captured titles and text, so it is printed only with
`--show-prompt`. Real output:

```
$ computer-history classify inspect --window 2026-11-17T10:07
Profile dev (branch 286-classify-inspect-runs at 1a2b3c4)
Window 2026-11-17 10:05-10:10 (local time), 2026-11-17T18:05:00Z
Ledger: labelled by run 1, attempt 1
  Computer History, confidence 0.90
  summary: Wrote the call audit
  tags: sqlite
Run 1: completed, started 2026-11-17 11:00, openai/gpt-oss-120b, digest v1
  5 windows (3 labelled, 2 afk) from 2026-11-17 10:00 to 2026-11-17 10:25
  20000 input and 300 output tokens, $0.0004
Call 1 (run 1) at 2026-11-17 11:00: 3 windows, 0.0s, 20000 input and 300 output tokens, $0.0004
  prompt: 2 messages, 853 characters (--show-prompt prints it)
  reply:
    {"labels": [{"window": "2026-11-17T18:00:00Z", "project": "Computer History", ...}]}
  errors: none
```

With `--show-prompt` each message follows `prompt:` under its role:

```
  prompt:
    [system]
    You label how a person spent five-minute classification windows of computer activity.
    ...
    [user]
    [2026-11-17T18:00:00Z] attended 5m · AFK 0s · unobserved 0s
    Cursor (5m): store/calls.py (5m)
```

A window with no ledger row says `Ledger: no row, so the window is still to
do`; a call that brought nothing back shows `reply: none, the call brought
nothing back` and its error, such as `ModelTimeout: OpenRouter did not answer
within 120s`.

## classify runs — recent classification runs

```bash
computer-history classify runs              # the 20 most recent
computer-history classify runs --limit 5
```

```
$ computer-history classify runs
Profile dev (branch 286-classify-inspect-runs at 1a2b3c4)
Recent classification runs, newest first:
  run 2  2026-11-17 12:00  failed (ModelTimeout)  7 windows (7 unobserved)  1 call, 1 failed  $0.0000
  run 1  2026-11-17 11:00  completed  5 windows (3 labelled, 2 afk)  1 call, 0 failed  $0.0004
```

A failed call is one whose reply was rejected or that brought nothing back.
A run that made calls shows `calls pruned` once the call audit has dropped
them.

## classify-backfill — labelling time past the horizon

```bash
computer-history classify-backfill --from 2026-10-20 --to 2026-10-22   # local dates, --to not included
computer-history classify-backfill --from 2026-10-20T11:00-07:00 --to 2026-11-04T04:00-08:00 --yes
computer-history classify-backfill --retry-failed                     # clear failed windows
```

The hourly run labels only the last 14 days (`classifier.horizon_days`), so
older time is labelled only on purpose: a
[classification backfill](../../GLOSSARY.md). The range must end by where the
horizon begins. It prints the windows still to do from where history begins
and the most they cost (the last week's mean cost per window sent, though AFK
and empty windows need no call), then asks; `--yes` skips the question, and
with no terminal to answer on the answer is no. It runs under the same spend
cap as the hourly run, newest day first, stopping where the cap would be
crossed and leaving the rest `capped`. It holds the run lock, marked as a
backfill's, and an hourly run that finds it skips at once (`Skipped: a
classify-backfill run holds the run lock; ...`, exit 0) instead of waiting.
Real output (fake model at $1.50 a call, half an hour of work on each of two
days):

```
$ computer-history classify-backfill --from 2026-10-20 --to 2026-10-22
Profile dev (branch main at 1a2b3c4), database .../ComputerHistory-dev/history.db
Backfill 2026-10-20 11:00 to 2026-10-22 00:00: 444 windows (1d 13h) still to do
  estimated cost: at most $4.44, since AFK and empty windows need no model call
  counts against the spend cap: $0.00 spent today, $0.00 this month; the newest windows go first and the run stops where the cap would be crossed
Label them? [y/N] y
Classified 444 windows from 2026-10-20 11:00 to 2026-10-22 00:00 (run 1): 6 labelled, 432 unobserved, 6 capped
  1 model call, 20000 input and 300 output tokens, $1.5000
  1 block rebuilt
  capped: the daily spend cap is reached until 2026-11-19 00:00; 6 windows left for then
```

Anything but `y` or `yes` prints `Nothing labelled.` and writes nothing. While
the cap holds it prints the plan and a `capped:` line and asks nothing; a
range reaching into the horizon is refused.

`--retry-failed` counts the failed windows, attempts left or not, and what
asking again costs at most, then asks before clearing their ledger rows; the
next `classify --once` takes the ones inside the horizon, a backfill the
older ones:

```
$ computer-history classify-backfill --retry-failed
Profile dev (branch main at 1a2b3c4), database .../ComputerHistory-dev/history.db
Retry 2 failed windows: at most $0.02 more against the spend cap when runs ask again
Clear them? [y/N] y
Cleared 2 failed windows: the next `classify --once` tries those inside the horizon again, `classify-backfill` those before it.
```

Time past the horizon still to do is a [needs-you item](../../GLOSSARY.md):
`status` shows it as a `Needs you` line with the command that labels it, and
the hourly run notifies it once (`needs-you.json` beside the database
remembers until it clears), as it does the monthly cap hit in 2 of the last 3
months.

## timeline — where a day went

```bash
computer-history timeline                     # today, local time
computer-history timeline --date 2026-11-17   # another day
computer-history timeline --json              # the same day as one JSON object
```

```
$ computer-history timeline --date 2026-11-17
Profile dev (branch 282-classify-tracer at 1a2b3c4)
Timeline for 2026-11-17 (local time):
  23:30-23:40      10m  Computer History: second
  23:40-23:45       5m  Wedding: Planned the wedding
  23:45-23:50       5m  AFK
  23:50-00:00      10m  Wedding: Planned the wedding (until 2026-11-18 00:10)
Total: labelled 25m, AFK 5m
```

A block crossing midnight counts only its part inside the day, and says where
it really starts or ends.

## work-types add and work-types list — the work-type vocabulary

```bash
computer-history work-types add \
  --type coding --definition "writing, changing or debugging code" --includes "programming, debugging" \
  --type "code review" --definition "reading someone else's change" --not coding
computer-history work-types add --type writing --definition "prose" --yes   # queue the bootstrap re-label without asking
computer-history work-types list
```

```
$ computer-history work-types add --type coding --definition "writing, changing or debugging code" --includes "programming, debugging" --type "code review" --definition "reading someone else's change" --not coding
Profile dev (branch 293-work-types at 1a2b3c4), database .../ComputerHistory-dev/history.db
Added 2 work types: coding, code review
Bootstrap re-label of all history: 0 windows, about $0.00, 0 days at the spend cap.
Queued: it starts at the next classification run.
$ computer-history work-types list
Profile dev (branch 293-work-types at 1a2b3c4), database .../ComputerHistory-dev/history.db
Work types (2 active):
  code review: reading someone else's change
    not: coding
  coding: writing, changing or debugging code
    includes: programming, debugging
```

A name is compared on its match key, so a type that differs only by case or
`-` is refused, and nothing in that command is stored:

```
$ computer-history work-types add --type Code-Review --definition again
Profile dev (branch 293-work-types at 1a2b3c4), database .../ComputerHistory-dev/history.db
work-types add failed: "code-review" is already the work type "code review"
```

Only you add work types; the classifier picks one of the active ones per
window, or `none`. Each `--type NAME` opens a type that the `--definition`,
`--includes` and `--not` after it fill (`work-types add --help` has each
one's rules); `--not` may name a type added in the same command.

### The bootstrap re-label

The first `add` also offers the [bootstrap re-label](../../GLOSSARY.md)
(DESIGN.md §3.3 has when it asks and how it runs) and prints its estimate;
`--yes` queues it without asking. Output from the tests, fake model, the
second with the typed answer shown:

```
$ computer-history work-types add --type coding --definition "writing code" --yes
Profile dev (branch 294-bootstrap-relabel at 1a2b3c4), database .../ComputerHistory-dev/history.db
Added 1 work type: coding
Bootstrap re-label of all history: 1,000 windows, 3,300,000 input and 300,000 output tokens, about $2.50, 2 days at the spend cap.
Queued: it starts at the next classification run.
$ computer-history work-types add --type coding --definition "writing code"
Profile dev (branch 294-bootstrap-relabel at 1a2b3c4), database .../ComputerHistory-dev/history.db
Added 1 work type: coding
Bootstrap re-label of all history: 1,000 windows, 3,300,000 input and 300,000 output tokens, about $2.50, 2 days at the spend cap.
Queue it? [y/N] n
Not queued: the next work-types add offers it again (--yes queues it without asking).
```

While it runs, `classify --once` counts the windows it labelled again and
`status` shows `bootstrap     20 of 21 days done`, adding `; paused: the
spend cap leaves nothing past the fresh-window reserve` when the cap is too
small for it to move.

## work-types suggest — candidates from your activity

```bash
computer-history work-types suggest           # text, one add line per candidate
computer-history work-types suggest --json    # the same suggestions as JSON
```

One call to the classifier's model over the last week of blocks (summary,
tags, project, top apps and domains, time). The model groups block ids into
candidates; the code sums each one's time, picks a few example summaries,
and leaves out anything too short, anything named like a project, a top app,
a website or a work type you have (an archived type counts as rejected), and
anything `work-types add` would refuse. Nothing is stored but the call's
cost, which counts against the spend cap; `classify runs` lists the call as a
`work-type suggestion`, and status's `last run` stays the last classification
run. Real output through the CLI with the test suite's fake model:

```
$ computer-history work-types suggest
Profile dev (branch 295-work-types-suggest at 1a2b3c4), database .../ComputerHistory-dev/history.db
Work-type suggestions from 5h classified in the last 7 days (4 blocks), run 5, $0.0004:

  writing (3h): prose written for other people
    e.g. Wrote the spend cap section of the spec; Drafted the wedding toast
    computer-history work-types add --type=writing '--definition=prose written for other people' '--includes=docs prose, drafting'

  code review (1h 30m): -reading someone else's change
    e.g. Reviewed the digest pull request
    computer-history work-types add '--type=code review' '--definition=-reading someone else'"'"'s change'

Left out: 1 a project, 1 an app, 1 a website, 1 an existing or archived work type, 1 breaks the work-type rules, 1 under an hour.
Nothing is stored until you run an add line.
```

Once work types exist it reads only the blocks with no active type, and may
offer to widen a type instead: the words to add to its includes, printed as
text until a command can change a type. It makes no call when the week holds
too little classified (or untyped) time, or when the call, priced by its own
size, would cross the spend cap:

```
$ computer-history work-types suggest
Profile dev (branch 295-work-types-suggest at 1a2b3c4), database .../ComputerHistory-dev/history.db
work-types suggest failed: not enough activity yet: 3h 55m classified in the last 7 days, suggestions need 4h
```

`status` points here once too much of the last week's classified time fits
no work type.

## logs — what the commands did

```bash
computer-history logs --since 1h               # 30m, 2h, 1d, or an ISO date/datetime
computer-history logs --level error            # this level and above
computer-history logs --run d5f6018a           # one run: one command invocation
computer-history logs --logger sources         # a logger and those below it
computer-history logs --level error --json     # the raw JSON lines
```

Every command logs to stderr as text and to `computer-history.jsonl` in
`$COMPUTER_HISTORY_LOG_DIR`, else `~/Library/Logs/computer-history/` for
stable and `~/Library/Logs/computer-history-dev/` for dev; `logs` reads its
own profile's folder, rotated files included, oldest first. Each record
carries `ts` (UTC), `level`, `logger`, `msg`, `run` (an id per invocation),
`cmd`, its fields, and `exc` for a traceback. Text output shows only plain
fields; nested ones (`streams`, `failures`) are in the JSON. Real output:

```
2026-12-01 15:45:49 ERROR   sources.cycle_report [ingest --watch 59eb34fe]  cycle failed: ingest failed on aw-afk: database error: database is locked  duration_ms=5199 retry_s=55 streak=1
  | Traceback (most recent call last):
  |   File ".../computer_history/sources/runner.py", line 88, in poll
  |     _poll_stream(conn, source, stream, project, outcomes, now=at)
  ...
  | sqlite3.OperationalError: database is locked
```

A command that fails for a reason it knows prints `<command> failed:
<reason>` on stderr, with no traceback, and exits 1 (`update failed: ...`,
`dev snapshot failed: ...`). A command that crashes logs `command crashed`
as CRITICAL with its traceback and exits 1. With no records yet, `logs` says `no log records yet in
<folder>`. Lines that are not a JSON record with a time are skipped, and
`logs` counts them on stderr (`skipped 3 log lines that are not a JSON
record with a time`).

## When the database can't be used

Every command opens the store the same way and refuses, with exit code 1 and
no traceback, when the database is:

- **newer** than this CLI (`cannot use ...: schema v6 is newer than this CLI
  understands (v5); upgrade computer-history`). Nothing is read or written.
- **busy** while opening for write, e.g. another process is migrating
  (`cannot open ...: database is locked` plus a try-again hint).
- **not a database** (`cannot open ...: file is not a database`).

An **outdated** schema is migrated by `ingest`, `backfill` and
`rebuild-signals`. `status` and `backfill --dry-run` never migrate: status
prints `note: this CLI uses schema v5; computer-history ingest will migrate
the database` and stops there, and a dry run refuses. A **missing** database
is created by `ingest` and `backfill` (only once planning succeeds), shown as
"not created yet" by `status`, and refused by `rebuild-signals`.

## Global flags

```bash
computer-history --db-path /tmp/scratch.db ingest   # or $COMPUTER_HISTORY_DB
computer-history status --aw-url http://127.0.0.1:5666/api/0
computer-history ingest --spool-path /tmp/spool     # or $COMPUTER_HISTORY_SPOOL
computer-history --log-level debug ingest           # or $COMPUTER_HISTORY_LOG_LEVEL
```

Without `--log-level` the JSON log gets INFO and stderr WARNING, since each
command prints its own report; `ingest --watch` logs INFO to stderr too. At
DEBUG, stderr shows tracebacks. Without `--spool-path` the spool is the
`spool/` folder beside the database, so a scratch database never collects the
real spool. Without `--db-path` the database is the profile's (see Profiles
above).
