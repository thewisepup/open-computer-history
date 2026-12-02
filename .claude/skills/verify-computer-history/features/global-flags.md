# Global flags

The flags every command takes before its name (`--db-path`, `--log-level`,
the hidden `--spool-reads`) and the ones the reading commands take after it
(`--aw-url`, `--spool-path`) choose the database, ActivityWatch, the spool
and how much is logged.

## Sub-features

- `flag-aw-url` a second `--aw-url` later on the line wins over the one `chv` adds.
- `flag-spool-path` `--spool-path` points `status` and `ingest` at another spool folder.
- `flag-log-level` `--log-level debug` adds DEBUG records to stderr.
- `flag-spool-reads` `--spool-reads` prints the spool version and record kinds this code reads, as one JSON line, and exits.

## How to get to it (user POV)

- `computer-history --db-path <file> <command>` (or `$COMPUTER_HISTORY_DB`)
- `computer-history status --aw-url <url>`, `computer-history ingest --spool-path <folder>`
- `computer-history --log-level debug ingest` (or `$COMPUTER_HISTORY_LOG_LEVEL`)
- `computer-history --spool-reads`

## Driving it with chv

Preconditions:

- A fresh run; `$C doctor` all `ok`.
- `AW="http://127.0.0.1:$(cat "${TMPDIR%/}/chv/$CHV_RUN/aw.port")/api/0"`, the
  run's fake ActivityWatch.

- **Spool reads** (`flag-spool-reads`). Run `$C cli --spool-reads`. Exit `0`,
  one JSON line with `spool_version` and `kinds` (the record kinds in
  `fixtures/spool/records.jsonl`, `screenshot` included) and nothing else: no
  `Profile` line, no database created.
- **Log level** (`flag-log-level`). Run `$C spool-seed`, then
  `$C cli --log-level debug ingest --aw-url "$AW"`. Exit `0`; stdout reads
  `Ingested from $AW and <run spool> into <run db>`, and stderr adds
  `DEBUG   sources.activitywatch.pull  event held back: still growing  bucket=aw-watcher-window_<host> ... title="live — chv"`.
  The transcript is `NN---log-level.txt`.
- **Spool path** (`flag-spool-path`). Make `${TMPDIR%/}/chv/$CHV_RUN/other-spool`.
  `$C cli status --spool-path <it>` shows it on the agent section's `spool`
  line (`0 finished files waiting, 0 in unreadable/  (<it>)`), and
  `$C cli ingest --spool-path <it>` reads `Ingested from <fake> and <it> into <run db>`.
- **ActivityWatch URL** (`flag-aw-url`). The ActivityWatch down steps in
  [ingest](./ingest.md) and [status](./status.md) pass
  `--aw-url http://127.0.0.1:9/api/0` after the one `chv` adds, and that one
  is used.

## Gotchas

- `chv cli` adds the fake's `--aw-url` only when its first word is `ingest`,
  `status`, `backfill` or `watchdog`. With a global flag first, the first word
  is the flag, so pass `--aw-url "$AW"` yourself: without it,
  `$C cli --log-level debug ingest` reads the real ActivityWatch on
  `127.0.0.1:5600` (it happened once while writing this file).
- `--log-level` goes before the command: `$C cli ingest --log-level debug`
  exits `2`, `computer-history: error: unrecognized arguments: --log-level debug`.
- `--db-path` is always the run's own, passed by `chv cli`; never pass another.
