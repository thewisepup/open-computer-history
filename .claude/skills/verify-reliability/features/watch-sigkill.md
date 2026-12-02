# Watch killed mid-cycle

When `ingest --watch` dies mid-cycle with no chance to clean up (SIGKILL,
a crash, power loss), the next start re-reads the spool files it had
stored but not yet removed, stores nothing twice, and removes them.

## Sub-features

- `sigkill-mid-cycle` the watch is killed after it stored part of a spool backlog, with files still in the spool.
- `sigkill-restart` the restarted watch's first cycle reads the leftover files as `dup`, inserts 0, and empties the spool.
- `sigkill-replay` a later `ingest` reads `inserted 0`; observations, ids and signals all match the records written.

## How to get to it (user POV)

- `kill -9` the backend LaunchAgent's `ingest --watch` (or lose power); launchd starts it again.

## Driving it with chv

Preconditions:

- A fresh run (`eval "$($C up)"`), `$C doctor` all `ok`.

- **Backlog.** Run `$R spool-backlog 300 60`: 300 finished files of 60
  captures each, a second apart, ending now. Ends `300 finished files in the spool`.
- **Kill mid-cycle.** Run `$R watch-sigkill`: it starts `ingest --watch`,
  waits until the spool holds fewer files than before, and sends SIGKILL.
  Real output, 2026-12-02:

  ```text
  spool finished files before: 300
  spool finished files after SIGKILL: 221
  ```

  The watch log has only the `watching (Ctrl-C to stop)` line: the cycle
  never finished. `$C sql "SELECT source, COUNT(*) n, COUNT(DISTINCT source_id) ids FROM observations GROUP BY source"`
  already reads `ax-text    18000  18000`.
- **Restart.** Run `$C watch-start`, then `$C watch-stop` (the Watch step in
  [ingest](../../verify-computer-history/features/ingest.md)). Real cycle line from `NN-watch.txt`:

  ```text
  INFO    sources.cycle_report  cycle ok: aw-afk +0 (1 dup, 1 held); aw-web +0 (0 dup, 0 held); aw-window +0 (3 dup, 1 held); ax-text +0 (13260 dup, 0 held); screenshot +0 (0 dup, 0 held)  duration_ms=167
  ```

  13260 is the 221 leftover files times 60 records.
- **Replay.** Run `$C cli ingest`: every stream `inserted      0`. Then
  `$C sql "SELECT o.source, COUNT(*) observations, COUNT(DISTINCT o.source_id) ids, COUNT(s.observation_id) signals FROM observations o LEFT JOIN signals s ON s.observation_id = o.id GROUP BY o.source"`
  reads `ax-text    18000  18000  18000`, and `$C spool-ls` shows no `*.jsonl` left.
  `$C cli status` reads `Ingest:        ok, last cycle ...` and `ax-text: no gaps since ...`.

## Gotchas

- A spool file is removed only once both the ax-text and screenshot streams
  stored it, and a cycle runs every ax-text file before the screenshot
  pass. So the first file to leave the spool means every ax-text record is
  already committed, and the kill lands in the window that matters: stored
  but not removed. A kill during the ax-text pass, before any file leaves,
  is not what `watch-sigkill` aims at and is unproven here.
- The cycle is fast (18000 records in about 0.6s), so a small backlog is
  gone before the kill lands: `watch-sigkill` warns `not mid-cycle` when no
  file is left. Write a bigger backlog and start again.
- `aw-afk` has no signals by design; compare signals on `ax-text`.
