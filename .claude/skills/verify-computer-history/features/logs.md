# Logs

`logs` prints the JSON log's records as text, filtered by time, level, run or
logger; every command writes that log, so it answers "what did ingest just do".

## Sub-features

- `logs-filter` `--since`, `--level`, `--run` and `--logger` narrow the records.
- `logs-json` `--json` prints the raw JSON lines.

## How to get to it (user POV)

- `computer-history logs --since 1h --level warning`
- `computer-history logs --json`

## Driving it with chv

Preconditions:

- A run that has logged something worth finding: the Rejected line step in
  [ingest](./ingest.md); `$C doctor` all `ok`.

- **Filter.** Run `$C cli logs --since 1h --level warning`. Exit `0`; the
  records go to stdout, among them
  `WARNING sources.capture_spool.adapter [ingest <id>]  spool file set aside  file=...`,
  where `<id>` is that ingest's own 8-hex run id (not `CHV_RUN`).
- **Run and logger.** Run `$C cli logs --run <id>` with that id. Only that
  ingest's records: the `spool file set aside` warning and its
  `INFO    sources.cycle_report [ingest <id>]  cycle ok: ...` line. Then
  `$C cli logs --since 1h --logger sources.capture_spool`: only the warning,
  since `--logger` keeps that logger and the ones below it.
- **JSON.** Run `$C cli logs --since 1h --json`. One JSON object per line.

## Gotchas

- `chv` points `COMPUTER_HISTORY_LOG_DIR` at the run's evidence `logs/`, so
  this reads only the run's own log, never the live one.
- `logs` writes its records to stdout and only the `Profile` line and its
  notices (`no log records yet in <dir>` for an empty log, `skipped N log
  line(s) ...` for unparseable lines) to stderr; the transcript keeps both.
- Filters that match nothing in a non-empty log print no records and no
  notice, exit `0`.
