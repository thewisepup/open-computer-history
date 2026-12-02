# computer-history verification map

The maintained source for verifying the `computer-history` CLI. Read this
index, then the feature file for what you are verifying.

## Baseline preconditions

- A fresh run from `eval "$($C up)"`, with
  `C=.claude/skills/verify-computer-history/scripts/chv`, run from the repo root.
- `$C doctor` reports every line `ok`.
- The run's database does not exist until the first `ingest` or `backfill`.
- The fake ActivityWatch holds the seed described in `../SKILL.md` (Launch).
- The spool is empty until a `spool-seed`.

## Driving conventions

- Drive every command through `$C cli`; never call `.venv/bin/computer-history`
  directly, which would default to the live database.
- Treat command lines as literal; the quoted output strings are the CLI's own.
- A feature that needs a fresh database starts its own run (`$C down`, then
  `eval "$($C up)"`).
- Put a global flag after the subcommand's name only where the subcommand
  takes it (`--spool-path`, `--aw-url`). `chv cli` adds the fake's `--aw-url`
  only when its first word is `ingest`, `status`, `backfill` or `watchdog`,
  so a global flag written first (`$C cli --log-level debug ingest`) reads
  the real ActivityWatch on `127.0.0.1:5600` (seen 2026-12-02). Pass
  `--aw-url` yourself then, as in Global flags below.

## Global flags

The CLI README's global flags, as a run drives them. Each step was run
2026-12-02.

- `--db-path`: `chv cli` always passes the run's own; never pass another.
- `--aw-url`: added by `chv cli` for the four commands above; a second
  `--aw-url` later on the line wins, which the ActivityWatch down steps in
  [ingest](./ingest.md) and [status](./status.md) use.
- `--spool-path`: `$C cli status --spool-path "${TMPDIR%/}/chv/$CHV_RUN/other-spool"`
  shows that folder on the `spool` line (`0 finished files waiting, 0 in
  unreadable/  (<that folder>)`), and `$C cli ingest --spool-path <same>`
  reads `Ingested from <fake> and <that folder> into <run db>`.
- `--log-level`: `AW="http://127.0.0.1:$(cat "${TMPDIR%/}/chv/$CHV_RUN/aw.port")/api/0"`,
  then `$C cli --log-level debug ingest --aw-url "$AW"`. Stderr adds
  `DEBUG   sources.activitywatch.pull  event held back: still growing  bucket=aw-watcher-window_<host> ... title="live — chv"`;
  the transcript is `NN---log-level.txt`.
- `--spool-reads`: `$C cli --spool-reads` prints one JSON line,
  `{"spool_version": 1, "kinds": ["capture", "excluded", "paused", "resumed", "slept", "woke", "screenshot"]}`,
  exit `0`, before any command runs; it touches neither ActivityWatch nor the
  database.

## Proof and skip reporting

- Proof is the numbered transcripts in `output/verify/<CHV_RUN>/`, each with
  command, exit code, stdout and stderr.
- Every mutation is followed by a read-only view (`$C sql`, `$C spool-ls`,
  or `$C cli status`).
- Report each entry point by sub-feature ID with its transcript file names.
- An entry point that could not be driven is reported with the command tried
  and the unmet precondition, never as verified through another path.

## Feature entry contract

Each feature file has an H1 title, a paragraph on the user-visible behavior,
then `Sub-features`, `How to get to it (user POV)`, `Driving it with chv`
(starting with `Preconditions:`), and `Gotchas`.

## Features

- [Ingest](./ingest.md): one poll and `--watch` across ActivityWatch and the
  spool; idempotence, held-back events, rejected spool lines.
- [Status](./status.md): database, sources, coverage gaps, capture agent,
  row counts and the stable sections; read-only on a missing database.
- [Backfill](./backfill.md): dry-run plan and the chunked history import.
- [Rebuild signals](./rebuild-signals.md): re-projecting the derived layer
  from stored observations.
- [Backup and restore](./backup.md): the daily backup beside the database and
  putting one back.
- [Logs](./logs.md): reading the run's JSON log back, filtered.
- [Watchdog](./watchdog.md): the capture agent, ActivityWatch and backend
  checks the stable install runs every minute.
- [Dev build-db](./dev-build-db.md): a synthetic dataset built into a folder,
  the cache, the refusals, `--force` and same-inputs determinism.

## Not driven by agents

These parts of the CLI README are never driven by a run; report them as not
driven, with the reason given here.

- `install` / `uninstall`, `update` / `rollback`: they change the stable
  install and its LaunchAgents. Covered by the fake-host unit tests
  (`tests/fake_host.py`) and the Mac pass (#110).
- `install-agent`: it replaces the real capture agent in `~/Applications`
  and registers it with launchd. Covered by the fake-host tests in
  `tests/unit/test_agent_install_guard.py`.
- `dev snapshot`: its source is always the live database.
- `check-agent-install`: reads the real checkout, GitHub CI and the stable
  install. #193 plans to delete it.
- `dev perf` / `dev bench`: CI gates, not user-facing behaviour.
- A dev run refused the live folder (Profiles): the command has to name the
  live folder, which `.claude/hooks/guard-live-data.py` blocks. Covered by
  `tests/unit/test_profile.py` (`test_dev_is_refused_the_live_database`);
  `dev build-db`'s own refusal is driven on the run's folder instead.
