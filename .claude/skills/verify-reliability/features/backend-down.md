# Backend down

When the backend stops (its LaunchAgent unloaded, a crash loop, a long
`update`) while ActivityWatch and the capture agent keep recording, the
next `ingest` picks up from each stream's saved progress and stores
everything recorded in the meantime, so `status` shows no coverage gap over
the outage. Until then `status` says the backend went quiet.

## Sub-features

- `outage-nothing-stored` while the backend is down, row counts do not move.
- `outage-status-silent` `status` reads the last cycle's age and the `backend` check's `PROBLEM: silent while you were active`.
- `outage-catch-up` the next `ingest` stores every ActivityWatch event and spool record made during the outage.
- `outage-no-gap` `status` after it has no aw-window, aw-afk or ax-text gap over the outage.
- `outage-idempotent` a second `ingest` inserts 0.

## How to get to it (user POV)

- `launchctl bootout` the backend LaunchAgent (or let it crash) for some
  minutes while working, start it again, then run `computer-history status`.

## Driving it with chv

Preconditions:

- A fresh run (`eval "$($C up)"`), `$C doctor` all `ok`.
- About 8 minutes: run the steps as one backgrounded script. The outage
  has to be longer than `status`'s gap threshold (`MIN_GAP_SECONDS`, 5m),
  or a missed stretch would not show and prove nothing.

- **Backend up.** Run `$R spool-write 'capture@-30m..0s/30s'` (61 captures),
  then `$C watch-start` and `$C watch-stop` (the Watch step in
  [ingest](../../verify-computer-history/features/ingest.md)). Its cycle, real, 2026-12-02:
  `cycle ok: aw-afk +4 (0 dup, 1 held); aw-web +2 (0 dup, 0 held); aw-window +17 (0 dup, 1 held); ax-text +61 (0 dup, 0 held); screenshot +0 (0 dup, 0 held)`.
- **Backend down 7 minutes.** Run `$R fill 7`. Each minute it closes the
  fake's growing window and AFK events (as a heartbeat would) and spools 2
  captures 30s apart. Then
  `$C sql "SELECT source, COUNT(*) n FROM observations GROUP BY source"`
  still reads `aw-afk 4`, `aw-web 2`, `aw-window 17`, `ax-text 61`, and
  `$C spool-ls` lists 7 finished files.
- **Catch up.** Run `$C cli ingest`. Real:

  ```text
    aw-afk      inserted      7  skipped      1  held back   1
    aw-web      inserted      0  skipped      0  held back   0
    aw-window   inserted      7  skipped      3  held back   1
    ax-text     inserted     14  skipped      0  held back   0
  ```

  One event per stream per minute and 7 files of 2 records: everything. The
  row counts read `aw-afk 11`, `aw-window 24`, `ax-text 75`.
- **Status.** Run `$C cli status`. Real, 2026-12-02, local time (outage
  10:18 to 10:25):

  ```text
  Ingest:        ok, last cycle 2026-12-02 10:18 (7m 6s ago)
  ...
    backend        PROBLEM: silent while you were active, last seen 2026-12-02 10:18 (7m 6s ago)
  ...
    aw-window        24 observations  latest end 2026-12-02 10:25  settled until 2026-12-02 10:25 (0s behind now)
    ax-text          75 observations  latest end 2026-12-02 10:24  settled until 2026-12-02 10:24 (29s behind now)
  ...
    warning: no aw-afk coverage from 2026-12-01 10:53 to 2026-12-02 09:38 (22h 45m)
    warning: no aw-web coverage from 2026-12-02 09:42 to 2026-12-02 09:58 (16m)
    warning: no aw-web coverage from 2026-12-02 10:02 to 2026-12-02 10:25 (23m 6s)
    warning: no aw-window coverage from 2026-12-01 10:53 to 2026-12-02 09:38 (22h 45m)
    ax-text from 2026-12-02 09:48 to 2026-12-02 10:25 (unobserved: aw-afk shows you active, no record within 1m, not paused or asleep):
    ax-text: no gaps since 2026-12-02 09:48
  ```

  No aw-afk, aw-window or ax-text warning touches 10:18 to 10:25.
- **Replay.** Run `$C cli ingest` again: every stream `inserted      0`.
  Then `$R down`.

## Gotchas

- The aw-web warnings are the fake's seed, not the outage: it has two
  4-minute tabs and nothing after 40 minutes before `up`, so the last aw-web
  warning runs to now on every run. The day-old aw-afk and aw-window
  warnings are the seed's gap between yesterday and 40 minutes ago (the
  `Sources and gaps` step in [status](../../verify-computer-history/features/status.md)).
- The `backend` check and the `Ingest:` age report the outage itself; they
  stay that way until a watch cycles again, since the catch-up here is a
  one-shot `ingest`, which does not write the watch's health file.
- `fill` waits inside its own command; one minute per round, nothing shortens it.
