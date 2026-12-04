# Dev build-db

`dev build-db` builds a synthetic dataset (a persona's invented history)
through the real backfill and poll, or reuses it from the dataset cache, and
copies its database, manifest of true answers and rendered source files into
`--out`. It refuses a live folder and an `--out` that already holds its
files unless `--force` is passed. The build also classifies the dataset through
a fake model (replaying a committed recording from `dev record-replies` where
one exists, else answering from the dataset's answer key), so the database
holds classification runs, windows, blocks and the persona's work types, and
the manifest a `classification` block. The same inputs give the same
observations, signals, window outcomes and blocks.

## Sub-features

- `build-db-run` `chv up --dataset` builds into the run folder: `history.db`, `manifest.json`, `rendered-spool/`.
- `build-db-same` the same inputs give the same row counts, and the counts match the manifest.
- `build-db-cache` a second build of the same inputs reads `reused from the cache`.
- `build-db-live` an `--out` in or under a folder holding the database or spool is refused, nothing written.
- `build-db-occupied` an `--out` that already holds the dataset's files is refused, naming them.
- `build-db-force` `--force` replaces those files.

## How to get to it (user POV)

- `computer-history dev build-db --persona developer --scenario typical --tier day --seed 1 --out <folder>`
- `computer-history dev build-db ... --out <folder> --force` to replace a build already there.

## Driving it with chv

Preconditions:

- No run is needed beforehand: `up --dataset` starts one. Use the `day`
  tier; a cold build of it takes a few seconds.
- Two empty dataset caches, so the first builds are cold:
  `K1="$(mktemp -d)"; K2="$(mktemp -d)"`. They outlive the runs (the
  Reused step needs `K1` again), so delete both at the end.
- `COUNTS` is
  `$C sql "SELECT (SELECT COUNT(*) FROM observations) AS observations, (SELECT COUNT(*) FROM signals) AS signals"`.

- **Build into the run** (`build-db-run`). Run
  `eval "$(COMPUTER_HISTORY_DATASET_CACHE=$K1 $C up --dataset developer/typical/day --seed 235)"`.
  `01-build-db.txt` has exit `0`, the command `dev build-db --persona developer
  --scenario typical --tier day --seed 235 --out <run folder>`, and stdout
  `Dataset persona=developer, scenario=typical, tier=day, seed=235, start=2026-01-05, timezone=America/Los_Angeles, heavy=1.0`,
  `built: $K1/<key>`, then `database <run folder>/history.db`,
  `manifest <run folder>/manifest.json` and
  `rendered-spool/ <run folder>/rendered-spool`, and last
  `0 windows replayed from a recording, 94 answered from the answer key`
  (the two add up to the manifest's `classification.replayed` +
  `answered_from_key`). `run.txt` adds
  `dataset:   developer/typical/day, seed 235` and `manifest:` lines. Run
  `COUNTS`, note the two numbers, then `$C down`.
- **Same inputs** (`build-db-same`). Repeat the build with `$K2`. Again
  `built:`, into `$K2` under the same `<key>`, and `COUNTS` gives the same
  two numbers. Then
  `$C sql "SELECT source, COUNT(*) FROM observations GROUP BY source"`
  equals the `observations` object in the run's `manifest.json`, source by
  source. An example of the numbers, from one run: seed 235 gave
  `6844  6805`; seed 236 gave `7163  7122`, with `aw-afk 41`, `aw-web 1247`,
  `aw-window 1812`, `ax-text 2033`, `screenshot 2030` in both the query and
  the manifest. Then `$C down`.
- **Reused** (`build-db-cache`). Repeat the build with `$K1`.
  `01-build-db.txt` reads `reused from the cache: $K1/<key>` and `COUNTS`
  is unchanged.
- **Live folder** (`build-db-live`). In the same run,
  `$C cli dev build-db --persona developer --scenario typical --tier day --seed 235 --out "${TMPDIR%/}/chv/$CHV_RUN"`
  (or a subfolder of it). Exit `1`, stderr
  `dev build-db refused: /private/var/.../chv/<run> is in /private/var/.../chv/<run>, which holds the live database or spool`;
  nothing is written (a subfolder `--out` is not even created). `chv cli`
  passes the run's `--db-path`, so the run folder is the live folder here.
- **Occupied** (`build-db-occupied`). `O="$(mktemp -d)"`, then the same
  `$C cli dev build-db ... --out "$O"` twice. The first exits `0` (`built:` or
  `reused from the cache:` under `~/Library/Caches/ComputerHistory/datasets/`);
  the second exits `1`, stderr
  `dev build-db refused: $O already holds history.db, manifest.json; pass --force to replace them`.
- **Force** (`build-db-force`). The same command with `--force`. Exit `0`,
  `reused from the cache: ...`; `ls -i "$O"` shows a new inode for
  `history.db`. Then `$C down` and `rm -rf "$O" "$K1" "$K2"`: `down` deletes
  none of them.

## Gotchas

- `$O` cannot sit in the run folder: that is the live folder for `chv cli`
  (the Live folder step).
- `chv cli` strips `COMPUTER_HISTORY_DATASET_CACHE`, so `$C cli dev build-db`
  always uses the shared cache in `~/Library/Caches/ComputerHistory/datasets/`;
  only `up --dataset` honours it. That cache is dev data shared by every
  worktree, safe to write and to delete.
- The cache key depends on the code and the dataset's recording, so whether the first `$C cli` build reads
  `built:` or `reused from the cache:` depends on what other worktrees built;
  use a new empty cache through `up --dataset` to see a cold build.
- `$C cli dev ...` writes its transcript as `NN-dev.txt` (chv labels by the
  first word).
- The live-folder refusal prints paths resolved, so a `$TMPDIR` under
  `/var/folders` reads `/private/var/folders/...`; the occupied refusal
  prints `--out` as passed.
- A generator change moves the row counts; assert that two builds agree and
  that they match the manifest, never the example numbers.
- The dataset's history is dated from `--start` (2026-01-05), so `$C cli status`
  on it reads every source as months behind now, with its gaps from that day;
  a later `ingest` adds the fake's recent events on top.
- An unknown name is refused by argparse with exit `2`
  (`argument --persona: invalid choice: 'nobody' (choose from developer, content-creator)`);
  `up --dataset` with one stops the fake and deletes the run.
