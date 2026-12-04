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
- A global flag written before the command (`$C cli --log-level debug ingest`)
  hides the command from `chv cli`, which then adds no `--aw-url`: pass
  `--aw-url` yourself, as [global flags](./global-flags.md) shows, or the run
  reads the real ActivityWatch.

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
  spool; idempotence, held-back events, rejected spool lines, ActivityWatch down.
- [Status](./status.md): database, sources, coverage gaps, capture agent,
  row counts and the stable sections, as text or `--json`; read-only on a
  missing database.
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
- [Classify](./classify.md): `classify --once`, `classify runs`,
  `classify inspect` and `classify-backfill` on a missing, empty and
  dataset database, and their no-key refusals.
- [Timeline and work types](./timeline-work-types.md): a day's classified
  blocks, and adding and listing work types with the bootstrap re-label.
- [Global flags](./global-flags.md): `--aw-url`, `--spool-path`,
  `--log-level` and `--spool-reads` as a run passes them.

## Not driven by agents

These parts of the CLI README are never driven by a run; report them as not
driven, with the reason given here.

- `install` / `uninstall`, `update` / `rollback`: they change the stable
  install and its LaunchAgents. Covered by the fake-host unit tests
  (`tests/fake_host.py`) and a manual pass on the Mac.
- `install-agent`: it replaces the real capture agent in `~/Applications`
  and registers it with launchd. Covered by the fake-host tests in
  `tests/unit/test_agent_install_guard.py`.
- `dev snapshot`: its source is always the live database.
- `check-agent-install`: reads the real checkout, GitHub CI and the stable
  install. Covered by `tests/unit/test_agent_install_guard.py`; it is
  planned for deletion.
- `dev perf` / `dev bench`: CI gates, not user-facing behaviour.
- `classifier set-key` and `dev eval set-key`: they prompt for a hidden key
  and write the real login Keychain entry every dev run shares.
- `classify --once` and `classify-backfill --from --to` with a key stored,
  and `work-types suggest`: each calls OpenRouter with the dev Keychain key,
  spends against the cap and sends captured titles; no flag points the CLI
  at a fake model. Covered by the unit tests' fake model; the no-key paths
  are in [classify](./classify.md).
- `dev record-replies`, `dev eval run` and `dev eval draw`: they need the
  eval's Keychain key and a real model, and write into the checkout's
  recordings or dev's `eval/` folder.
- `dev eval review`: it serves on 127.0.0.1 until Ctrl-C and reads and
  writes dev's real `eval/` folder, not the run's.
- A dev run refused the live folder (Profiles): the command has to name the
  live folder, which `.claude/hooks/guard-live-data.py` blocks. Covered by
  `tests/unit/test_profile.py` (`test_dev_is_refused_the_live_database`);
  `dev build-db`'s own refusal is driven on the run's folder instead.
