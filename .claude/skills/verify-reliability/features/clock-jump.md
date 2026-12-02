# Clock jump across spool files

When the Mac's clock jumps forward and then back, the capture agent keeps
naming finished spool files in order (each name after the last one it used,
`capture-agent/README.md`), but the records inside carry the jumped times.
`ingest` stores every record of every file once, keeps the ax-text progress
at the newest record that is not in the future, so later records still move
it, and `status` judges the agent's last capture from the real clock.

## Sub-features

- `clock-all-stored` the files before, during and after the jump are all stored, each record once.
- `clock-progress-not-future` ax-text progress stays at the newest record that is not ahead of now.
- `clock-later-moves` a record written after the jump still moves progress.
- `clock-status` `status` shows the future record as `latest end` but `settled until` and `last capture` stay at now.

## How to get to it (user POV)

- Set the clock forward, then back, while capturing; run `computer-history ingest`, then `computer-history status`.

## Driving it with chv

Preconditions:

- A fresh run (`eval "$($C up)"`), `$C doctor` all `ok`.

- **Three files across the jump.** Run, in one Bash call:
  `$R spool-write 'capture@-5m..0s/30s'` (before),
  `$R spool-write --name +62m 'capture@+60m..+62m/30s'` (clock an hour ahead, file named for it),
  `$R spool-write --name +62m 'capture@-3m..-2m/30s'` (clock back; the agent names it after the last file).
  `$C spool-ls` lists them in that order. Real names, 2026-12-02:
  `20261202T181537.067Z.jsonl` (11 records), `20261202T191737.118Z.jsonl` (5),
  `20261202T191737.173Z.jsonl` (3).
- **Ingest.** Run `$C cli ingest`. `ax-text     inserted     19`.
  `$C sql "SELECT source, position, settled_until FROM ingest_progress WHERE source='ax-text'"`
  reads `2026-12-02T18:15:37.067000Z` for both: the first file's newest record,
  not the hour-ahead one. `$C sql "SELECT COUNT(*) n, COUNT(DISTINCT source_id) ids, SUM(started_at > strftime('%Y-%m-%dT%H:%M:%fZ','now')) future FROM observations WHERE source='ax-text'"`
  reads `19  19  5`.
- **Status.** Run `$C cli status`. Real output, 2026-12-02, local time:

  ```text
    capture agent  ok: recording, last seen 2026-12-02 10:15 (1s ago)
  ...
    ax-text          19 observations  latest end 2026-12-02 11:17  settled until 2026-12-02 10:15 (1s behind now)
  ...
    ax-text: no gaps since 2026-12-02 10:10
  ...
    last capture  2026-12-02 10:15 (1s ago)
  ```

- **A later record moves progress.** Run `$R spool-write --name +62m 'capture@0s'`,
  then `$C cli ingest` (`ax-text     inserted      1`); progress reads
  `2026-12-02T18:15:47.310000Z`. A second `$C cli ingest` reads
  `ax-text     inserted      0`, and the table holds `20  20` records and ids.
  `$C spool-ls` shows no `*.jsonl` left.

## Gotchas

- Only the agent's clock jumps here: the backend reads the real clock, and
  nothing in the CLI moves it. A backend whose own clock was ahead and left
  progress in the future (the adapter's `position > now` branch in
  `computer_history/sources/capture_spool/adapter.py`) is unproven here; it
  needs a clock seam or `faketime`, which this Mac does not have.
- `spool-write` names a file for `--name` (an offset from now) and moves it
  1ms later while that name is taken; give the after-jump files the jumped
  name, as the agent would, or they sort before the hour-ahead file.
- `latest end` reads the hour-ahead record until real time passes it; that
  is the stored data, not a fault.
