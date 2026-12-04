# Status

`status` reports, without writing anything, the database, whether
ActivityWatch answers, each source's freshness, coverage gaps reported as
unobserved time, the capture agent's health and the row counts, then
classification (API key, last run, backlog, work types, spend), the
database's backups and the stable install's state.

## Sub-features

- `status-missing` a database that does not exist yet reads `not created yet` and is not created.
- `status-sources` each source line shows observations, latest end and settled-until lag.
- `status-gaps` gaps of 5m or more are warnings of unobserved time, never idle.
- `status-checks` the `Watchdog checks` block: one line each for `capture agent`, `ActivityWatch` and `backend`, in the watchdog's words.
- `status-agent` the capture agent section: last capture, spool, today, paused, app agreement with aw-window.
- `status-screenshots` the screenshots section: last kept, counts by status, disk, the no-permission warning.
- `status-aw-down` ActivityWatch unreachable opens with a banner and its check reads `unreachable`.
- `status-json` `--json` prints the same report as one JSON object.
- `status-classification` the `Classification:` block: API key, last run, what is classified, `Needs you`, work types and spend; printed even without a usable database.
- `status-stable` the `Backups`, `Stable install`, `Stable install's LaunchAgents` and `Stable watchdog` sections.
- `status-newer` a database newer than the CLI is reported and refused, never written.
- `status-outdated` an outdated schema gets a note and is not migrated.
- `status-not-a-database` a file that is not a database is refused with no traceback.

## How to get to it (user POV)

- `computer-history status`
- `computer-history status --spool-path <folder>` for another spool.
- `computer-history status --json` for the same report as one JSON object.

## Driving it with chv

Preconditions:

- A fresh run; `$C doctor` all `ok`.

- **Missing database.** Run `$C cli status`. Exit `0`; stdout opens
  `Profile dev (branch ... at ...), database ...`, then has
  `(not created yet; run \`computer-history ingest\`)`,
  `ActivityWatch: http://... (sources: aw-afk, aw-web, aw-window)` and
  `Ingest:        no \`ingest --watch\` has reported yet`; the checks read
  `capture agent  cannot tell: nothing recorded yet`,
  `ActivityWatch  ok: recording, last seen ...` and
  `backend        cannot tell: silent, but aw-afk does not show you active`
  while the run is under about a minute old; after that the fake's growing
  `not-afk` event counts as active time and it reads
  `backend        PROBLEM: silent while you were active` (seen 2026-12-01 at
  64s). Then `$C sql "SELECT 1"` refuses with `chv: no database at ... yet`:
  none was created.
- **Agent before any record.** Run `$C cli backfill` (a database with
  ActivityWatch rows only), `$C spool-seed --now`, then `$C cli status`.
  The section is one line plus the spool:
  `Capture agent: has not reported yet (no ax-text records stored)` and
  `spool 1 finished file waiting (oldest 0s), 0 in unreadable/`. The checks
  already read `capture agent  ok: recording`: they judge the spooled record too.
- **Agent alive.** Run `$C cli ingest`, then `$C cli status`. The
  `Watchdog checks` block reads `capture agent  ok: recording, last seen ...`,
  `ActivityWatch  ok: recording, last seen ...` and
  `backend        PROBLEM: silent while you were active` (no watch has reported;
  the Watch step in [ingest](./ingest.md) turns it `ok`). The `Capture agent:`
  block has `last capture ... (Ns ago)`, `today 1 captures stored` and
  `app agreement 1 of 1 captures match aw-window (0 differ, 0 without aw-window data)`.
- **Agent not alive.** Start a fresh run. Run `$C spool-seed` (fixture records
  dated 2026-11-18), `$C cli ingest`, `$C cli status`. The checks read
  `capture agent  PROBLEM: silent while you were active, last seen 2026-11-18 ...`.
- **Sources and gaps.** The same output's `Sources:` block lists `aw-afk 4`,
  `aw-web 2`, `aw-window 17`, `ax-text 9`, `screenshot 5` observations; `Coverage gaps` has
  `warning: no aw-web coverage from ... (16m ...)` and an
  `ax-text ... while you were active` line.
- **Screenshots.** With ActivityWatch rows only, `Screenshots: none stored
  yet (no screenshot records)`. After the fixture ingest above: `last kept
  2026-11-18 ...`, `all stored 1 kept, 1 duplicate, 1 secure-field, 1
  no-permission, 1 failed`, `disk 179.1 KB in total, 0 B today`, and
  `permission    last recorded missing 2026-11-18 ..., missing since 2026-11-18 ...; no screenshot record since says whether it is held`,
  since the fixture's newest screenshot record is a days-old `no-permission`
  (the `warning:` form needs one from the last 5 minutes). Coverage
  reads `screenshot: not checked (coverage is judged from ax-text records)`.
- **Rows.** The `Rows:` block's `observations` equals
  `$C sql "SELECT COUNT(*) FROM observations"`.
- **JSON.** Run `$C cli status --json`. Stdout is one object with the keys
  `generated_at`, `database`, `activitywatch`, `ingest`, `watchdog_checks`,
  `sources`, `coverage_gaps`, `capture_agent`, `screenshots`, `rows`,
  `signals_projection`, `classification`, `backups`, `stable_install`,
  `launch_agents`, `stable_watchdog`; the
  `Profile` line goes to stderr, so stdout parses as JSON.
- **ActivityWatch down.** Run `$C cli status --aw-url http://127.0.0.1:9/api/0`
  (the later flag wins). After the `Profile` line, stdout has `!! ActivityWatch
  is UNREACHABLE at http://127.0.0.1:9/api/0: nothing new can be ingested.`, the
  `ActivityWatch:` line has no sources list, and the checks read
  `ActivityWatch  cannot tell: unreachable, since ...` with the connection error.
- **Classification** (`status-classification`). Every output has a
  `Classification:` block between `Rows:` and `Backups:`. Its first line is
  `off: no API key, run \`classifier set-key\`` while the dev Keychain entry
  `ComputerHistory-dev OpenRouter API key` is unset (a property of this Mac,
  not the run: every dev run shares that entry; `status --json` names it as
  `classification.keychain_service`). On a missing, newer or outdated
  database that is all it prints. After the fixture ingest it adds
  `last run      never`, `classified    nothing yet, <n> windows (...) still to do`,
  `work types    none yet, suggestions after a few hours of activity` and
  `spend         $0.00 today of $2.00, $0.00 this month of $20.00` (the
  default caps; no config file beside the run's database). On a
  `up --dataset developer/typical/day` run it reads
  `last run      2026-01-06 00:04 (...): completed, 177 windows, $0.0009`,
  `classified    nothing to do: all settled time is older than the classification horizon`,
  `Needs you     <n> windows before ... are unlabelled, past the horizon; at most $... to label with \`computer-history classify-backfill --db-path <run db> --from ... --to ...\``
  and `work types    6 active (\`computer-history work-types list\`)`.
  `$C cli status --json` has `classification.api_key` `"unset"`,
  `work_types` and `frontier.backlog`.
- **Stable sections.** After `Classification:` every output has `Backups:` (`none yet (the daily
  backup takes one a day into <run folder>/backups/daily)` until a
  [backup](./backup.md)), `Stable install:` (`this run      dev`, then the
  stable install's versions), `Stable install's LaunchAgents:` and
  `Stable watchdog:`.
- **Newer database** (`status-newer`). After the Agent alive steps, set
  `DB="${TMPDIR%/}/chv/$CHV_RUN/history.db"` and mark it newer than the CLI:
  `sqlite3 "$DB" "PRAGMA user_version=99"`. `$C cli status` exits `1`; stdout
  keeps `Database: ... (... KB, schema v99)`, the checks and the stable
  sections, skipping Sources through Rows; stderr
  `cannot use <run db>: schema v99 is newer than this CLI understands (v10); upgrade computer-history`
  (`v10` is this CLI's schema: the newest migration's number, `ls computer_history/store/migrations | tail -1`; v10 on 2026-12-03).
  `$C cli status --json` has `"state": "newer"`, `"schema_version": 99` and
  `"supported_schema_version": 10` under `database`. `$C cli ingest` exits `1`
  with the same stderr.
- **Outdated database** (`status-outdated`). `sqlite3 "$DB" "PRAGMA user_version=5"`.
  `$C cli status` exits `0` with
  ``note: this CLI uses schema v10; `computer-history ingest` will migrate the database. No store details until then.``
  after the Ingest line, and `$C cli backfill --dry-run` exits `1` with
  ``cannot read <run db>: this CLI uses schema v10; `computer-history ingest` will migrate the database``.
- **Not a database** (`status-not-a-database`). Remove `$DB-wal` and
  `$DB-shm`, then overwrite `$DB` with a line of plain text. `$C cli status`
  exits `1` with no `Database:` line and stderr
  `cannot open <run db>: file is not a database`; `$C cli ingest` and
  `$C cli rebuild-signals` exit `1` with the same line. Start a fresh run
  after.

## Gotchas

- `status` never migrates: on an outdated schema it prints a `note:` after the
  Ingest line, then the checks and the stable sections, skipping Sources
  through Rows (exit `0`).
- A check reads `ok: recording` only while its subject was seen in the last 5
  minutes (the watchdog's default threshold). Run the Agent alive steps in one
  Bash call: a record seeded 12 minutes before the `status` read
  `capture agent  PROBLEM: silent while you were active` (seen 2026-11-30).
- Labels and counts are padded (`today         1 captures stored`,
  `aw-afk            4 observations`); match the words and numbers, not the spacing.
- On a missing database `status` prints the database, ActivityWatch and
  Ingest lines, the checks, `Classification:` (its key line only) and the
  stable sections; Sources through Rows need
  a database to exist.
- The stable sections are read, never written, from the live install on this
  machine (its versions, LaunchAgents and watchdog state); assert their
  headings and `this run      dev`, not their values.
- An `ok` on `ActivityWatch` needs buckets named for this host; the fake
  names them `<watcher>_<hostname>`, as ActivityWatch does.
- A check whose subject was seen in the last instant can read `0s ahead of now`.
- Gap lines depend on the clock; assert the phrases and durations, not times.
- `aw-web` is settled until now (no growing event), so its lag reads `0s`.
- `today` counts only stored records; a spooled record is not in it until ingested.
- Until some ax-text record is stored, the agent section is the one-line form
  even when the spool holds a fresh record.
- `status --json` is as read-only as the text report: on a fresh run it
  reads `"state": "missing"`, `"created": false` under `database`, with
  `rows` and `sources` `null` (`classification` is never `null`), and no
  database file appears. After the
  fixture ingest its `rows.observations` (37) equals the text `Rows:` block
  and `$C sql "SELECT COUNT(*) FROM observations"`.
- The Newer, Outdated and Not a database steps write the run's database with `sqlite3`
  directly, the one step that does not go through the CLI; aim it only at
  `${TMPDIR%/}/chv/$CHV_RUN/history.db`. A database busy while another
  process migrates it (`cannot open ...: database is locked`) is not driven:
  `tests/unit/test_store_open.py` covers it.
