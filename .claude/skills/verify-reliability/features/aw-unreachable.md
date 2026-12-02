# ActivityWatch unreachable

While ActivityWatch does not answer, every `ingest --watch` cycle fails
(the spool streams still run). The fifth failure in a row
(`ALERT_AFTER_FAILURES` in `computer_history/sources/ingest_health.py`) alerts once,
later failures within the hour do not alert again, `status` opens with a
FAILING banner, and the first cycle that succeeds logs `ingest recovered`,
sends the cleared alert and resets the streak.

## Sub-features

- `streak-counts` each failed cycle logs `cycle failed: ... ActivityWatch unreachable ...` with `streak=1` up to `streak=N`.
- `streak-alerts-once` `alerted_at` is set on the fifth failure and unchanged on the sixth.
- `streak-status` `status` shows the FAILING banner, the `Ingest:` line and the `backend` check while it lasts.
- `streak-clears` the first ok cycle logs `ingest recovered  failed_cycles=N`, and the health file goes back to 0 failures with no `alerted_at`.

## How to get to it (user POV)

- Quit ActivityWatch for five minutes or more while the backend runs; a
  notification reads `ingest failing for 5 cycles. Run \`computer-history status\`.`,
  and `ingest recovered.` once it is back.

## Driving it with chv

Preconditions:

- A fresh run (`eval "$($C up)"`), `$C doctor` all `ok`, then `$C cli ingest`
  so the database exists.
- About 7 minutes: run the steps below as one backgrounded script, since
  each cycle is 60s.

- **Watch against a dead port.** Run `URL="$($R dead-port)"`, then
  `$R watch-bg --aw-url "$URL" --wait`. The first cycle line, real, 2026-12-02:

  ```text
  ERROR   sources.cycle_report  cycle failed: ax-text +0 (0 dup, 0 held); screenshot +0 (0 dup, 0 held); then ingest failed: ActivityWatch unreachable at http://127.0.0.1:58764/api/0: <urlopen error [Errno 61] Connection refused>  duration_ms=8 retry_s=60 streak=1
  ```

- **Alert at five.** Run `$R wait-log 'streak=5' 420`, then `$R health`. Real:

  ```json
  "consecutive_failures": 5,
  "failing_since": "2026-12-02T18:14:45.018978+00:00",
  "alerted_at": "2026-12-02T18:18:45.036454+00:00",
  "sources_unavailable": true
  ```

- **Not again at six.** Run `$R wait-log 'streak=6' 120`, then `$R health`:
  `"consecutive_failures": 6` with the same `"alerted_at": "2026-12-02T18:18:45.036454+00:00"`.
- **Status while failing.** Run `$C cli status` (it reads the health file
  beside the run's database; its own `--aw-url` is the run's live fake). Real:

  ```text
  !! ingest is FAILING since 2026-12-02 10:14 (6 cycles): ActivityWatch unreachable at http://127.0.0.1:58764/api/0: <urlopen error [Errno 61] Connection refused>
  ...
  Ingest:        FAILING since 2026-12-02 10:14 (6 cycles), last cycle 2026-12-02 10:19 (0s ago)
  ...
    backend        FAILING: running, but its cycles fail (ingest alerts on that), last seen 2026-12-02 10:19 (0s ago) (ActivityWatch unreachable at http://127.0.0.1:58764/api/0: <urlopen error [Errno 61] Connection refused>)
  ```

- **Clears.** Run `$R aw-up` (the fake now answers on that port), then
  `$R wait-log 'ingest recovered' 120`. Real watch log:

  ```text
  INFO    sources.cycle_report  cycle ok: aw-afk +0 (1 dup, 1 held); aw-web +0 (0 dup, 0 held); aw-window +0 (4 dup, 1 held); ax-text +0 (0 dup, 0 held); screenshot +0 (0 dup, 0 held)  duration_ms=13
  INFO    sources.cycle_report  ingest recovered  failed_cycles=6 failing_since=2026-12-02T18:14:45.018978+00:00
  ```

  `$R health` reads `"consecutive_failures": 0`, `"alerted_at": null`,
  `"last_error": null`. `$C cli status` reads
  `Ingest:        ok, last cycle ...` and `backend        ok: recording, last seen ...`.
  `$C cli logs --level info` shows the same lines from the run's JSON log.
  Then `$R down`.

## Gotchas

- The notifications themselves are not seen: `chv` runs with
  `COMPUTER_HISTORY_NOTIFY=0`, which returns before `osascript`. `alerted_at`
  is set exactly when the streak calls notify, and is cleared in the step
  that sends `ingest recovered.`, so the health file is the proof; the
  message text is unit-tested in `tests/unit/test_ingest_health.py`.
- `aw-up`'s fake is seeded at its own start, so the recovering cycle reads
  its seed as `dup` (it overlaps what the first `ingest` stored), not new rows.
- `dead-port` records a port that is free at that moment; it does not hold
  it. If another run takes it during the wait, cycles stop failing and
  `wait-log 'streak=5'` times out, and `aw-up` refuses because `/info`
  answers for another run. Start again with a new `dead-port`.
- The repeat alert waits an hour (`ALERT_REPEAT`); a run never reaches it.
- Failed cycles print `retry_s=60`: with the connection refused at once, the
  next cycle is a full `POLL_INTERVAL_SECONDS` later.
