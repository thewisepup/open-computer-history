# Classify

`classify --once` labels the settled 5-minute windows the hourly run has not
decided yet, through a model reached over the network with the profile's
Keychain API key; `classify-backfill` does the same for time past the
horizon, after a plan and a confirmation. `classify runs` and
`classify inspect` read the audit back. With no key both labelling commands
refuse before deciding anything; the audit commands need no key.

## Sub-features

- `classify-missing-db` `classify --once`, `runs`, `inspect` and `classify-backfill --retry-failed` on a missing database are refused, and none is created.
- `classify-runs-empty` `classify runs` on a database with no runs prints `No classification runs yet.`
- `classify-inspect-no-row` `classify inspect` on an undecided window reads `Ledger: no row`.
- `classify-runs-dataset` `classify runs` lists a dataset's runs, newest first.
- `classify-inspect-dataset` `classify inspect` shows a dataset window's ledger row, its run and the kept call with its reply.
- `classify-no-key` `classify --once` with no key fails, exit `1`, and starts no run.
- `backfill-no-key` `classify-backfill --from --to` with no key fails, exit `1`.
- `backfill-retry-none` `classify-backfill --retry-failed` with no failed windows says so and writes nothing.
- `classify-arguments` argument errors exit `2`: `classify` with neither `--once` nor a subcommand, `classify-backfill` with no range, `runs --limit 0`.

## How to get to it (user POV)

- `computer-history classify --once` (the hourly `classify` LaunchAgent runs it)
- `computer-history classify runs [--limit N]`
- `computer-history classify inspect --window <time> [--show-prompt]`
- `computer-history classify-backfill --from <time> --to <time> [--yes]`
- `computer-history classify-backfill --retry-failed [--yes]`

## Driving it with chv

Preconditions:

- A fresh run; `$C doctor` all `ok`.
- Run `$C cli status` first and read the `Classification:` block. Drive
  `classify-no-key` and `backfill-no-key` only while it reads
  `off: no API key, run \`classifier set-key\``. If it shows the key set, a
  `classify --once` or a `classify-backfill --from --to` would call
  OpenRouter with Brandon's dev key and spend money: report both as not
  driven, with that reason.

- **Missing database** (`classify-missing-db`). On the fresh run,
  `$C cli classify runs`, `$C cli classify inspect --window 2026-11-17T10:07`,
  `$C cli classify --once` and `$C cli classify-backfill --retry-failed`
  each exit `1`, stderr
  `no database at <run db>; run \`computer-history ingest\` first`; the run
  folder has no `history.db` afterwards. `classify --once` takes its run
  lock before it opens the database, so it leaves an empty `.classify.lock`
  there; the other three leave nothing (seen 2026-12-04).
- **Empty** (`classify-runs-empty`, `classify-inspect-no-row`). `$C cli ingest`,
  then `$C cli classify runs` prints `No classification runs yet.` and
  `$C cli classify inspect --window 2026-11-17T10:07` prints
  `Window 2026-11-17 10:05-10:10 (local time), 2026-11-17T18:05:00Z`,
  `Ledger: no row, so the window is still to do` and
  `Calls: none kept for this window`.
- **Dataset** (`classify-runs-dataset`, `classify-inspect-dataset`). `$C down`,
  `eval "$($C up --dataset developer/typical/day --seed 235)"`. Take a
  labelled window:
  `$C sql "SELECT window_start FROM classification_windows WHERE outcome='labelled' LIMIT 1"`
  (`2026-01-05T17:15:00.000000Z`); `$C sql "SELECT outcome, COUNT(*) FROM classification_windows GROUP BY outcome"`
  reads `afk 9`, `labelled 94`, `unobserved 74` for seed 235.
  `$C cli classify runs --limit 3` prints
  `Recent classification runs, newest first:` and
  `  run 1  2026-01-06 00:04  completed  177 windows (94 labelled, 9 afk, 74 unobserved)  16 calls, 0 failed  $0.0009`.
  `$C cli classify inspect --window 2026-01-05T17:15:00.000000Z` prints
  `Ledger: labelled by run 1, attempt 1`, a `<project> · <work type>, confidence ...`
  line, `Run 1: completed, started 2026-01-06 00:04, openai/gpt-oss-120b, digest v2`,
  `Call 1 (run 1) ...: 6 windows, ...`, `  prompt: 2 messages, ... (--show-prompt prints it)`,
  `  reply:` with the JSON labels, and `  errors: none`.
- **No key** (`classify-no-key`, `backfill-no-key`). After the Dataset step,
  `$C cli classify --once` exits `1`, stderr
  `classify failed: no API key, run \`classifier set-key\``;
  `$C cli classify-backfill --from 2026-10-01 --to 2026-10-02` exits `1`,
  stderr `classify-backfill failed: no API key, run \`classifier set-key\``.
  `$C sql "SELECT COUNT(*) FROM classification_runs"` still reads `1`.
- **Retry none** (`backfill-retry-none`). `$C cli classify-backfill --retry-failed`
  prints `No failed windows to retry.`, exit `0`.
- **Arguments** (`classify-arguments`). `$C cli classify` exits `2` with
  `give either --once or one of inspect and runs`; `$C cli classify-backfill`
  with `give --from and --to, or --retry-failed`;
  `$C cli classify runs --limit 0` with
  `argument --limit: not a positive whole number: '0'`.

## Gotchas

- Run the Dataset step's `inspect` before `classify --once`: `classify --once`
  prunes call rows past the call retention before it asks for the key, so
  even a no-key run deletes the dataset's January calls. Afterwards
  `classify runs` reads `calls pruned` and `inspect` reads
  `Calls: none kept for this window` (the README's `classify --once` section
  says so; it is not a bug).
- No flag, environment variable or config key points the CLI at a fake
  model; only `dev build-db` uses one. A labelling run with a key always
  calls OpenRouter.
- `--window`, `--from` and `--to` without an offset are local time:
  `--window 2026-01-05T17:15` is 01:15Z the next day, not the 17:15Z window.
- The dev Keychain entry is shared by every dev run and worktree; `status`
  reads only whether it exists.
- `$C cli classify ...` writes `NN-classify.txt`, and `classify-backfill`
  `NN-classify-backfill.txt`.
