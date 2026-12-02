# Blocks are rebuilt from window labels, never edited in place

Each classification window's validated label is stored on its ledger row, so
uncorrected blocks are a projection of those labels: every run (and every
re-label, bootstrap re-label or late-data redo) deletes the uncorrected blocks
in the range it touched, widened to their neighbours, and assembles them again
in one transaction. This replaces per-case logic for extending a block across
hourly runs and for editing blocks on a re-label with one operation. Corrected
blocks are walls: an auto block never overlaps or merges into one, and inserts
skip time a corrected block holds, so a correction landing mid-run survives.

## Consequences

- An uncorrected block's id changes whenever it is rebuilt. `blocks` uses
  `AUTOINCREMENT` so a deleted id is never handed to a different block: a
  stale id fails loudly instead of a correction landing on the wrong time.
- Anything that keeps a reference to a block (weekly reviews, saved links)
  stores its time range and labels, not its id. M6 chooses whether
  corrections address blocks by id or by time range.

## Considered options

- **Extend blocks in place** (grow the last auto block each run): rejected,
  since every re-label and late-data case needs its own merge logic.
- **Keep the id when a rebuilt block starts at the same time**: rejected,
  since block 42 could quietly grow or change project, and a correction sent
  against what the user saw would lock in labels they never saw.
