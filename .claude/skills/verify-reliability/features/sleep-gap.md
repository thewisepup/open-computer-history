# Sleep and capture holes

When the Mac sleeps, the capture agent writes a `slept` record and a `woke`
record. `status` counts the stretch between them as explained, so it shows
no warning, while a hole with no record, no pause and no sleep is a warning
of unobserved time: `while you were active` when aw-afk shows the user
active, `cannot be judged: no aw-afk data` when aw-afk has nothing. Neither
form ever calls the hole idle.

## Sub-features

- `sleep-explained` a `slept` then `woke` stretch while aw-afk shows the user active has no warning, and `today` counts `1 slept, 1 woke`.
- `sleep-unexplained` the same stretch without the two records is a `while you were active` warning.
- `sleep-hole-active` a hole while aw-afk shows the user active is a `while you were active` warning.
- `sleep-hole-unjudged` a hole with no aw-afk data is a `cannot be judged: no aw-afk data` warning.

## How to get to it (user POV)

- Close the lid, open it later, run `computer-history status`: the `Coverage gaps` block's
  `ax-text` lines and the `Capture agent:` block's `today` line.

## Driving it with chv

Preconditions:

- A fresh run (`eval "$($C up)"`), `$C doctor` all `ok`. The fake's aw-afk
  shows the user active for the 40 minutes before `up`, one span.

- **Explained sleep, plus a hole.** Run
  `$R spool-write 'capture@-35m..-25m/30s' 'slept@-25m' 'woke@-15m' 'capture@-15m..-12m/30s' 'capture@-4m..0s/30s'`,
  then `$C cli ingest` (`ax-text     inserted     39`), then `$C cli status`. Real
  output, 2026-12-02, local time (sleep 09:49 to 09:59, hole 10:02 to 10:10):

  ```text
    ax-text from 2026-12-02 09:39 to 2026-12-02 10:14 (unobserved: aw-afk shows you active, no record within 1m, not paused or asleep):
    warning: no ax-text coverage from 2026-12-02 10:03 to 2026-12-02 10:09 (6m), while you were active
  ...
    today         37 captures stored, 0 excluded, 0 cut off, 0 timed out, 1 slept, 1 woke
  ```

  The ten-minute sleep has no line; the eight-minute hole is a 6m warning
  (each record covers 1m either side). `$C sql "SELECT json_extract(payload,'\$.kind') kind, COUNT(*) n FROM observations WHERE source='ax-text' GROUP BY kind"`
  reads `capture 37`, `slept 1`, `woke 1`.
- **Same stretch, no sleep records.** Start a fresh run. Run
  `$R spool-write 'capture@-35m..-25m/30s' 'capture@-15m..-12m/30s' 'capture@-4m..0s/30s'`,
  `$C cli ingest`, `$C cli status`. Real output, 2026-12-02:

  ```text
    warning: no ax-text coverage from 2026-12-02 09:51 to 2026-12-02 09:59 (8m), while you were active
    warning: no ax-text coverage from 2026-12-02 10:04 to 2026-12-02 10:10 (6m), while you were active
  ...
    today         37 captures stored, 0 excluded, 0 cut off, 0 timed out, 0 slept, 0 woke
  ```

- **Hole without aw-afk data.** Start a fresh run. Run
  `$R spool-write 'capture@-52m..-50m/30s' 'capture@-38m..0s/30s'`, `$C cli ingest`,
  `$C cli status`. The fake has no aw-afk data before 40 minutes ago. Real output, 2026-12-02:

  ```text
    ax-text from 2026-12-02 09:23 to 2026-12-02 10:15 (unobserved: aw-afk shows you active, no record within 1m, not paused or asleep):
    warning: no ax-text coverage from 2026-12-02 09:26 to 2026-12-02 09:35 (9m), cannot be judged: no aw-afk data
  ```

## Gotchas

- The fake's aw-afk shows the user active through the sleep, which a real
  Mac would not. That makes the test stricter: the `slept` record alone
  explains time aw-afk calls active. On a real Mac, aw-afk's next `not-afk`
  span after `slept` also ends the sleep, so a lost `woke` cannot hide a
  whole day.
- A warning needs `MIN_GAP_SECONDS` (5m) of hole after the
  `CAPTURE_TOLERANCE` (1m) each record covers on either side; leave holes
  of at least 7 minutes.
- Times print in local time, offsets in `spool-write` are from now in UTC;
  assert the phrases and durations, not the clock times.
- The real lid-close is in #110; this proves only what `status` does with
  the records the agent writes.
