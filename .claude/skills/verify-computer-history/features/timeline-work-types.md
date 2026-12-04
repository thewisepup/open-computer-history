# Timeline and work types

`timeline` prints one local day of classified blocks (project, work type,
summary) with its AFK and unobserved stretches and a `Total:` line, as text
or `--json`. `work-types add` stores work types and, on the first add,
queues the bootstrap re-label of all history with a local cost estimate (no
model call; the next classification run does the work); `work-types list`
shows the active types. All three read or write only the database.

## Sub-features

- `timeline-no-db` `timeline`, `work-types list` and `work-types add` on a missing database are refused.
- `timeline-empty` a day with nothing classified reads `nothing classified on this day yet`.
- `timeline-day` a dataset day lists its blocks and a `Total:` line; `--json` is one object.
- `timeline-bad-date` a `--date` that is not `YYYY-MM-DD` is refused by argparse, exit `2`.
- `work-types-list-empty` `No work types yet: ...` on a database with none.
- `work-types-add` the first add stores the type, prints the bootstrap estimate and `Queued:`.
- `work-types-add-again` a later add prints only `Added ...`: the bootstrap is already queued.
- `work-types-add-refused` a name that differs from an existing one only in case is refused and nothing is stored.

## How to get to it (user POV)

- `computer-history timeline [--date YYYY-MM-DD] [--json]`
- `computer-history work-types add --type NAME --definition "..." [--includes a,b] [--not x] [--yes]`
- `computer-history work-types list`

## Driving it with chv

Preconditions:

- A fresh run; `$C doctor` all `ok`.

- **No database** (`timeline-no-db`). `$C cli timeline` and
  `$C cli work-types list` exit `1`, stderr
  `no database at <run db>; run \`computer-history ingest\` first`.
- **Empty** (`timeline-empty`, `work-types-list-empty`). `$C cli ingest`, then
  `$C cli timeline` prints `Timeline for <today> (local time):` and
  `  nothing classified on this day yet`; `$C cli work-types list` prints
  ``No work types yet: add some with `computer-history work-types add --type NAME --definition "..."`.``
- **First add** (`work-types-add`).
  `$C cli work-types add --type coding --definition 'writing code'` prints
  `Added 1 work type: coding`,
  `Bootstrap re-label of all history: 0 windows, about $0.00, 0 days at the spend cap.`
  and `Queued: it starts at the next classification run.`
  `$C cli work-types list` reads `Work types (1 active):` and
  `  coding: writing code`.
- **Add again** (`work-types-add-again`).
  `$C cli work-types add --type review --definition 'reading code'` prints
  only `Added 1 work type: review`; `list` reads `Work types (2 active):`.
- **Dataset day** (`timeline-day`, `work-types-add-refused`). `$C down`,
  `eval "$($C up --dataset developer/typical/day --seed 235)"`.
  `$C cli timeline --date 2026-01-05` lists lines like
  `  09:15-09:25      10m  Pixel Notes · research: Using Google Chrome` and
  `  12:10-12:50      40m  AFK`, ending
  `Total: labelled 7h 50m, AFK 45m, unobserved 6h 10m`;
  `$C cli timeline --date 2026-01-05 --json` is one object with the keys
  `day`, `start`, `end`, `entries`, `seconds`. `$C cli work-types list` reads
  `Work types (6 active):` (`coding`, `comms`, `meeting`, `research`,
  `review`, `writing`). `$C cli work-types add --type Coding --definition x`
  exits `1`, stderr `work-types add failed: "coding" is already the work type "coding"`,
  and `list` still reads 6.
- **Bad date** (`timeline-bad-date`). `$C cli timeline --date nope` exits `2`,
  `argument --date: not a YYYY-MM-DD date: 'nope'`.

## Gotchas

- The dataset's build adds its work types without queueing the bootstrap,
  so the first `add` on a dataset run prints the estimate
  (`94 windows, ... 1 day at the spend cap` for seed 235) and queues it; read
  it back with `$C sql "SELECT * FROM bootstrap_relabel"`. Pass `--yes` there:
  above $2 the add asks `Queue it? [y/N]`, which a non-tty answers no.
- The day is cut at this Mac's local midnight, not the dataset's
  `America/Los_Angeles`; on a Mac in another timezone a dataset day spills
  onto the neighbouring dates.
- The `Profile` line is on stdout for text and on stderr with `--json`.
- `$C cli work-types ...` writes `NN-work-types.txt`.
