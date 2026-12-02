---
name: verify-reliability
description: Script backend outages, sleep gaps, a SIGKILLed `ingest --watch`, an unreachable ActivityWatch and clock jumps against an isolated verify-computer-history run, and capture transcripts as proof. Use when proving the M4 reliability boxes without closing the lid, or after changing the watch loop, the failure streak, spool reading or sleep coverage in `status`.
---

# Verify reliability

Each scenario breaks something on purpose inside one isolated run of
[verify-computer-history](../verify-computer-history/SKILL.md) and proves
from the real CLI's output that ingest recovers. Read that skill's Launch,
Doctor, Evidence and Cleanup first: every run here is a `chv` run, with its
own database, spool, log folder and fake ActivityWatch, and nothing touches
the live install, the live log or `127.0.0.1:5600`.

`scripts/rel` adds what the scenarios need on top of `chv`. Run both from
the repo root:

```bash
C=.claude/skills/verify-computer-history/scripts/chv
R=.claude/skills/verify-reliability/scripts/rel
eval "$($C up)"        # one fresh run per scenario
$C doctor              # every line ok before driving
$R help                # every rel command, one line each
```

`rel` needs `CHV_RUN` set (each Bash call starts fresh:
`export CHV_RUN=<id>`). It strips `COMPUTER_HISTORY_*` the way `chv` does,
logs into the run's `logs/`, sets `COMPUTER_HISTORY_NOTIFY=0`, and writes
its transcripts into the same numbered sequence in
`output/verify/<CHV_RUN>/`.

## Commands

| Command | Does |
|---|---|
| `$R spool-write [--name OFFSET] SPEC...` | One finished spool file built from the spool fixture's records. `SPEC` is `KIND@OFFSET` or `KIND@FROM..TO/STEP`, offsets from now like `-20m`, `+1h`, `0s`; kinds `capture`, `slept`, `woke`, `paused`, `resumed`. Prints the file name, record count and time range. |
| `$R spool-backlog FILES RECORDS` | `FILES` finished files of `RECORDS` captures a second apart, oldest first, ending now. |
| `$R fill MINUTES` | The backend is down: once a minute, `aw-advance` on the run's fake and a spool file of that minute's captures. Waits inside the one command. |
| `$R watch-bg [--aw-url URL] [--wait]` | `ingest --watch` in the background against any ActivityWatch URL; `--wait` returns after its first cycle line. |
| `$R watch-sigkill` | Starts `ingest --watch`, sends SIGKILL once the spool holds fewer files than before, and records the counts and the watch log. |
| `$R wait-log REGEX [SECONDS]` | Waits (default 420s) for a line of `rel`'s watch log to match, and prints it. |
| `$R watch-stop` | Stops `rel`'s watch. |
| `$R dead-port` | Prints an ActivityWatch URL on a free port nothing answers on, and keeps the port. |
| `$R aw-up` / `$R aw-down` | Serves the fake ActivityWatch (verify-computer-history's `fake_aw.py`, seeded the same way) on the kept port / stops it. |
| `$R health` | Shows the run's `ingest-health.json`: the watch's failure streak and when it alerted. |
| `$R down` | Stops `rel`'s watch and fake, then runs `$C down`. |

## Scenarios

Read [`features/README.md`](features/README.md), then the file for the
scenario you are verifying, and drive every sub-feature it lists. Report
each by sub-feature ID with its transcript file names; one that could not
be driven is reported with the command tried and what failed, never as
verified another way.

## Gotchas

- A real reboot and a real lid-close sleep stay in #110, Brandon's pass on
  his Mac. These scenarios prove what the backend does with the records,
  outages and kills they script, not that macOS delivers them.
- Use `$R down`, not `$C down`, once `rel` started a watch or a fake:
  `$C down` knows only `chv`'s own processes and deletes the run's folder
  under a running `rel` watch.
- `ingest --watch` cycles every 60s and nothing shortens it, so the outage
  and failure-streak scenarios take about 7 minutes of wall time each. Wait
  inside one command (`fill`, `wait-log`), or run the whole scenario as one
  backgrounded script; a separate shell `sleep` between calls can stall.
- `COMPUTER_HISTORY_NOTIFY=0` stops every notification before `osascript`,
  so the alert's text is never seen. The proof the alert fired is
  `alerted_at` in `ingest-health.json`, which the failure streak sets in the
  same step that calls notify. Seeing the text needs a product seam (a
  notification sink the CLI can be pointed at); `osascript` is called by
  absolute path, so a shim on `PATH` does not catch it.
- Only the capture agent's clock jumps in these scenarios; the backend
  reads the real clock and has no seam to move it.
- Times in the CLI's output are local; offsets in `spool-write` are from
  now. Assert phrases, counts and durations, not clock times.
