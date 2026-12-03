# Watchdog

`watchdog` checks whether the capture agent and the ingest backend have gone
silent for 5 minutes while you are active, and whether ActivityWatch has
(active or not), prints one line each, and notifies (or clears a
notification) when that changes. It keeps its state in `watchdog.json` beside
the database.

## Sub-features

- `watchdog-agent` the capture agent is `ok: recording` from its newest record, stored or still in the spool.
- `watchdog-aw` ActivityWatch is `ok: recording` from this machine's AFK and window buckets.
- `watchdog-backend` the backend is `ok: recording` from `ingest-health.json`, which only `ingest --watch` writes.
- `watchdog-cannot-tell` a check without enough data reads `cannot tell: ...`, never silent.

## How to get to it (user POV)

- `computer-history watchdog` (the stable install runs it every minute).

## Driving it with chv

Preconditions:

- A run with a fresh capture (`$C cli backfill`, `$C spool-seed --now`,
  `$C cli ingest`); `$C doctor` all `ok` right before each watchdog drive
  (see Gotchas).

- **Without a watch.** Run `$C cli watchdog`. Exit `0`; stdout has
  `Watchdog (silent after: capture agent 5m, ActivityWatch 5m, backend 5m)`,
  `capture agent  ok: recording, last seen ...`,
  `ActivityWatch  ok: recording, last seen ...` and
  `backend        cannot tell: nothing recorded yet`.
- **With a watch.** `$C watch-start`, then `$C cli watchdog`:
  `backend        ok: recording, last seen ... (Ns ago)`. Then `$C watch-stop`.
- **State kept.** `watchdog.json` now sits in the run's state folder
  (`$TMPDIR/chv/$CHV_RUN/`), beside `ingest-health.json`.
- **Old records.** On a fresh run with only the fixture (`$C spool-seed`,
  `$C cli ingest`):
  `capture agent  cannot tell: silent, but watched only since the watchdog resumed, last seen 2026-11-18 ...`.

## Gotchas

- Never drive it with the fake ActivityWatch down: when ActivityWatch is
  unreachable the watchdog runs `pgrep` and `open` to relaunch the real app,
  which `COMPUTER_HISTORY_NOTIFY=0` does not stop. While the fake answers, it
  runs neither.
- `$C cli watchdog` adds `--aw-url` itself; without it the watchdog reads the
  live ActivityWatch on 5600.
- The fake names its buckets after this machine's `gethostname()`, which is
  how the watchdog picks "this host". The real ActivityWatch can use another
  name (`<name>.local` where Python returns a short name); the live watchdog
  then reads `ActivityWatch  cannot tell: no AFK or window bucket for this
  host`, which the fake does not reproduce.
- Before any `watchdog` run has written `watchdog.json`, `status`'s
  `Watchdog checks` read harsher: with only the fixture and no watch, it
  printed `PROBLEM: silent while you were active` for `capture agent` and
  `backend` where `watchdog` prints `cannot tell: ...`. After one `watchdog`
  run, `status` matches it.
- Going `silent` and the `notified:` line need 5 minutes of silence; a short
  run does not reach them.
- `backend        FAILING: ...` (the watch runs but its cycles fail; it
  clears a notified problem and never notifies) needs a failing
  `ingest --watch` cycle, which these recipes do not produce.
