# Dev build-db

`dev build-db` builds a synthetic dataset (a persona's invented history)
through the real backfill and poll, or reuses it from the dataset cache, and
copies its database, manifest of true answers and rendered source files into
`--out`. It refuses a live folder and an `--out` that already holds its
files unless `--force` is passed; the same inputs always give the same rows.

## Sub-features

- `build-db-run` `chv up --dataset` builds into the run folder: `history.db`, `manifest.json`, `rendered-spool/`.
- `build-db-cache` a second build of the same inputs reads `reused from the cache`.
- `build-db-live` an `--out` in or under a folder holding the database or spool is refused, nothing written.
- `build-db-occupied` an `--out` that already holds the dataset's files is refused, naming them.
- `build-db-force` `--force` replaces those files.
- `build-db-same` the same inputs give the same row counts, and the counts match the manifest.

## How to get to it (user POV)

- `computer-history dev build-db --persona developer --scenario typical --tier day --seed 1 --out <folder>`
- `computer-history dev build-db ... --out <folder> --force` to replace a build already there.

## Driving it with chv

Preconditions:

- No run is needed beforehand: `up --dataset` starts one. Use the `day` tier;
  a cold build of it took 1 to 2 seconds (2026-12-02).
- `K1` and `K2` are two new empty folders under your scratchpad, used as
  dataset caches so the first builds are cold.

- **Build into the run.** Run
  `eval "$(COMPUTER_HISTORY_DATASET_CACHE=$K1 $C up --dataset developer/typical/day --seed 235)"`.
  `01-build-db.txt` has exit `0`, the command `dev build-db --persona developer
  --scenario typical --tier day --seed 235 --out <run folder>`, and stdout
  `Dataset persona=developer, scenario=typical, tier=day, seed=235, start=2026-01-05, timezone=America/Los_Angeles, heavy=1.0`,
  `built: $K1/<key>`, then `database <run folder>/history.db`,
  `manifest <run folder>/manifest.json` and
  `rendered-spool/ <run folder>/rendered-spool`. `run.txt` adds
  `dataset:   developer/typical/day, seed 235` and `manifest:` lines.
- **Rows.** Run `$C sql "SELECT (SELECT COUNT(*) FROM observations) AS observations, (SELECT COUNT(*) FROM signals) AS signals"`.
  `6844  6805` (2026-12-02); then `$C down`.
- **Same inputs.** Repeat both steps with `$K2`. Again `built:` (into `$K2`,
  the same `<key>`) and the same `6844  6805`. With `--seed 236`:
  `7163  7122`, and `$C sql "SELECT source, COUNT(*) FROM observations GROUP BY source"`
  (`aw-afk 41`, `aw-web 1247`, `aw-window 1812`, `ax-text 2033`,
  `screenshot 2030`) equals the `observations` object in the run's
  `manifest.json`.
- **Reused.** Repeat the build with `$K1`. `01-build-db.txt` reads
  `reused from the cache: $K1/<key>` and the counts are unchanged.
- **Live folder.** In any run, `$C cli dev build-db --persona developer
  --scenario typical --tier day --seed 235 --out "${TMPDIR%/}/chv/$CHV_RUN"`
  (or a subfolder of it). Exit `1`, stderr
  `dev build-db refused: /private/var/.../chv/<run> is in /private/var/.../chv/<run>, which holds the live database or spool`;
  nothing is written (a subfolder `--out` is not even created). `chv cli`
  passes the run's `--db-path`, so the run folder is the live folder here.
- **Occupied.** `O="$(mktemp -d)"`, then the same `$C cli dev build-db ...
  --out "$O"` twice. The first exits `0` (`built:` or `reused from the cache:`
  under `~/Library/Caches/ComputerHistory/datasets/`); the second exits `1`,
  stderr `dev build-db refused: $O already holds history.db, manifest.json; pass --force to replace them`.
- **Force.** The same command with `--force`. Exit `0`, `reused from the
  cache: ...`; `ls -i "$O"` shows a new inode for `history.db`. Then
  `rm -rf "$O"`: `down` does not delete it.

## Gotchas

- `chv cli` strips `COMPUTER_HISTORY_DATASET_CACHE`, so `$C cli dev build-db`
  always uses the shared cache in `~/Library/Caches/ComputerHistory/datasets/`;
  only `up --dataset` honours it. That cache is dev data shared by every
  worktree, safe to write and to delete.
- The cache key depends on the code, so whether the first `$C cli` build reads
  `built:` or `reused from the cache:` depends on what other worktrees built;
  use a new empty cache through `up --dataset` to see a cold build.
- `$C cli dev ...` writes its transcript as `NN-dev.txt` (chv labels by the
  first word).
- Refusal paths are printed resolved, so a `$TMPDIR` under `/var/folders`
  reads `/private/var/folders/...`.
- The row counts above are for the code at 2026-12-02; a generator change
  moves them. Assert that two builds agree and that they match the manifest,
  not the numbers.
- The dataset's history is dated from `--start` (2026-01-05), so `$C cli status`
  on it reads every source as about `330d ... behind now` with its gaps from
  that day; a later `ingest` adds the fake's recent events on top.
- An unknown name is refused by argparse with exit `2`
  (`argument --persona: invalid choice: 'nobody' (choose from developer, content-creator)`);
  `up --dataset` with one stops the fake and deletes the run.
