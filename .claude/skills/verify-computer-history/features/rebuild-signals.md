# Rebuild signals

`rebuild-signals` wipes the derived `signals` table and re-projects every
stored observation through its source's projector, aborting and rolling back
when the result would shrink suspiciously or more than half the observations
that should project (not AFK, excluded, paused or resumed records) are
malformed.

## Sub-features

- `rebuild-same` a rebuild with unchanged projectors keeps the same count.
- `rebuild-missing` a missing database is refused, not created.
- `rebuild-not-a-database` a file that is not a database is refused with exit `1`.
- `rebuild-observations-untouched` raw observations are never changed.

## How to get to it (user POV)

- `computer-history rebuild-signals`
- `computer-history rebuild-signals --allow-shrink`

## Driving it with chv

Preconditions:

- A fresh run; `$C doctor` all `ok`.

- **Missing database.** Run `$C cli rebuild-signals`. Exit `1`, stderr
  `no database at ...; run \`computer-history ingest\` first`, no traceback;
  `$C cli status` still reads `not created yet`.
- **Populate.** Run `$C spool-seed` and `$C cli ingest`.
- **Before.** Run `$C sql "SELECT COUNT(*) FROM signals"` and
  `$C sql "SELECT COUNT(*), SUM(LENGTH(payload)) FROM observations"`.
- **Rebuild.** Run `$C cli rebuild-signals`. Exit `0`; stdout opens
  `Rebuilt signals in <run db> from stored observations`, then `signals before`
  equals `signals after` (30 after the fixture ingest), `skipped 0 (malformed payloads)`
  and `projection v1 (secrets scrubbed)`.
- **After.** Repeat both `sql` queries. Signals count unchanged; observations
  count and payload length identical to Before.
- **Not a database** (`rebuild-not-a-database`). The Not a database step in
  [status](./status.md) runs `$C cli rebuild-signals` on a text file: exit
  `1`, stderr `cannot open <run db>: file is not a database`.

## Gotchas

- Signals cover captures, slept and woke records only for ax-text (excluded,
  paused and resumed records project to nothing), every screenshot record
  whatever its status, and no `aw-afk` event, so signals < observations is
  expected: the fixture run stores 37 observations and 30 signals (aw-web 2,
  aw-window 17, ax-text 6, screenshot 5; check with
  `$C sql "SELECT source, COUNT(*) FROM signals GROUP BY source"`).
- The shrink guard fires only when there were at least 50 signals before and
  the rebuild keeps under half of them; the seed's 30 never reach 50, and
  unchanged projectors keep every signal. Reaching `--allow-shrink` needs a
  code change and is out of this map's reach.
- `skipped` is padded like the other counts (`skipped   0  (malformed payloads)`);
  match the words and numbers, not the spacing.
