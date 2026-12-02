# Open Computer History: MVP Design Doc

_Status: draft under active review; last updated 2026-11-18. Companion to
[PRD.md](PRD.md). §10 = open decisions; §11 = decision log (context and
rationale live there)._

**[proposed]** = awaiting Brandon's confirmation. Everything else is decided.

---

## 1. Overview

A local macOS system that records computer activity, classifies it into
projects and work types with an LLM, and exposes the result to AI assistants
(MCP) and a local web UI — ending each week in a review with 1–3 concrete
automation suggestions.

**v1 scope:**

- Capture: ActivityWatch **and** a custom Swift capture agent (AX text +
  screenshots, on-device OCR).
- Corrections and project/work-type management in v1, via MCP write tools and
  the UI. (PRD Later's "manual corrections" = corrections-as-rules.)
- One hard-coded OpenRouter model.
- Full rewrite as a Python package; the POC was deleted on 2026-12-01,
  before M6 replaces it.

**Principles (kept from the POC):**

- Raw observations are immutable.
- One service layer behind REST, CLI, and MCP.
- Bounded, purpose-built AI tools: summaries by default, evidence on request.
- Honest coverage reporting — gaps are surfaced, never guessed.
- Localhost only, no auth.
- Captured text (titles, URLs, AX/OCR) is untrusted data, never instructions.

## 2. System architecture

```
┌─────────────────────────── macOS ───────────────────────────┐
│                                                              │
│  ActivityWatch          Capture Agent (Swift)                │
│  (window, AFK, Chrome)  (AX text, screenshots, OCR)          │
│        │                        │                            │
│        ▼                        ▼                            │
│  ┌──────────────── Ingest: source adapters ───────────────┐  │
│  │  poll / backfill → observations + signals (SQLite)     │  │
│  └──────────────────────────┬──────────────────────────────┘ │
│                             ▼                                │
│  ┌──────────── Classifier (scheduled, hourly-ish) ─────────┐ │
│  │  5-min windows → LLM (OpenRouter, text only) → blocks   │ │
│  │  weekly: bottleneck ranking → review + suggestions      │ │
│  └──────────────────────────┬──────────────────────────────┘ │
│                             ▼                                │
│                     SQLite (single file)                     │
│                             │                                │
│        ┌────────────────────┼────────────────────┐           │
│        ▼                    ▼                    ▼           │
│   REST /api           MCP /mcp             React UI at /     │
│   (UI + scripts)      (read + write)       (FastAPI-served)  │
│                             │                                │
└─────────────────────────────┼────────────────────────────────┘
                              ▼
               Claude (direct) · ChatGPT (Secure MCP Tunnel)
```

- One FastAPI process: API + MCP + UI + scheduler. Capture agent is a
  separate login-launched process; ActivityWatch is a separate app.
- URL layout: REST under `/api/*`, MCP at `/mcp`, React UI at `/`.
- **Package layout:** each package under `computer_history/` opens its
  `__init__.py` with a flow diagram, the one map of its modules.
  **[proposed]** for later milestones: `classify/` (windowing, prompts, the
  OpenRouter client, scheduler jobs), `review/` (bottleneck ranking, weekly
  review, suggestions), `api/` (FastAPI routes under `/api`), `mcp/` (MCP
  tools) and `ui/` (the React app FastAPI serves).

## 3. Data model (SQLite)

One SQLite file per profile: stable's live
`~/Library/Application Support/ComputerHistory/history.db`, and dev's
`~/Library/Application Support/ComputerHistory-dev/history.db`. A run is stable
only when its code sits in a version folder under the live folder's
`versions/` that carries the `installed` marker; anything else is dev, and
path resolution refuses dev any database, spool or screenshots path in the
live folder. The one sanctioned read of live data from dev is `dev snapshot`:
SQLite's online backup of the live database, opened read-only, into dev's.
Screenshots live on disk; the DB stores paths and extracted text.

Global rules:

- **Time:** all stored timestamps are UTC ISO-8601, uniform precision. Week/day
  *boundaries* are computed in local time at query time; boundary-spanning
  blocks are clipped when summing.
- **Naming:** project names, work-type names and tags are lowercased and
  trimmed on write. Display casing is a later nicety.

### 3.1 Layer 1: `observations` (raw, immutable)

One generic table; a new capture source = a new `source` value + adapter, no
schema change.

```sql
observations (
  id           INTEGER PRIMARY KEY,
  source       TEXT NOT NULL,      -- 'aw-window' | 'aw-afk' | 'aw-web' | 'ax-text' | 'screenshot'
  source_id    TEXT,               -- id in the source system; dedup on re-ingest
  started_at   TEXT NOT NULL,
  ended_at     TEXT NOT NULL,
  payload      TEXT NOT NULL,      -- source JSON, verbatim
  ingested_at  TEXT NOT NULL,
  UNIQUE (source, source_id)
)
```

- Strictly insert-only: no updates, deletes, or upsert carve-outs. Triggers
  reject any `UPDATE` or `DELETE` on the table.
- **Settled-events rule:** an event is ingested only once closed (superseded,
  or older than a stability margin: 120 s, or 190 s for `aw-afk`, which
  aw-watcher-afk can still extend for its 185 s pulsetime). Handles AW
  growing the current event in place; the minutes of lag are invisible at
  hourly classification.

### 3.2 Layer 1.5: `signals` (normalized, rebuildable)

Content sources projected into one typed table so consumers read one shape.
Normalization is computation, not just reshaping: domain extraction from URLs,
text hygiene (capping, whitespace collapse). `ax-text` signals keep the first
10,000 characters, and `screenshot` signals the first 10,000 of the recognized
text; the raw observation keeps everything.

```sql
signals (
  observation_id INTEGER PRIMARY KEY REFERENCES observations(id),
  source      TEXT NOT NULL,
  started_at  TEXT NOT NULL,
  ended_at    TEXT NOT NULL,
  app         TEXT,             -- from aw-window
  domain      TEXT,             -- extracted from url (the "time by site" unit)
  url         TEXT,             -- from aw-web
  title       TEXT,
  text        TEXT,             -- AX / OCR text, cleaned and capped
  extras      TEXT              -- leftover source-specific fields, JSON
)
```

- 1:1 with observations; **PK = observation id** (stable across rebuilds).
- Written in the same transaction as the observation, projected from its
  stored payload by the projector of the adapter that claims its source (§4).
  Ingest and rebuild route through the same `sources/projection.py`, so a
  rebuild reproduces ingest's rows exactly.
- Disposable: `rebuild-signals` wipes and re-projects from raw. No per-row
  versions; one meta-table row records the mapping code version.
- `extras` is write-only: display, never filter/aggregate. A query needing a
  field in it = promote to a column (migration + rebuild).
- AFK is **not** in signals — it's state, not content (§4.3).

### 3.3 Layer 2: derived activity

```sql
projects (
  id             INTEGER PRIMARY KEY,
  name           TEXT NOT NULL UNIQUE,
  status         TEXT NOT NULL,    -- 'proposed' | 'confirmed' | 'archived'
  merged_into_id INTEGER REFERENCES projects(id),  -- merge tombstone
  created_at     TEXT NOT NULL
)

work_types (
  id          INTEGER PRIMARY KEY,
  name        TEXT NOT NULL UNIQUE,
  description TEXT,                -- in classifier prompt: synonyms this type absorbs
  status      TEXT NOT NULL,       -- 'active' | 'archived'
  created_at  TEXT NOT NULL
)

blocks (
  id           INTEGER PRIMARY KEY,
  started_at   TEXT NOT NULL,      -- 5-minute aligned
  ended_at     TEXT NOT NULL,
  project_id   INTEGER REFERENCES projects(id),     -- NULL = Unassigned
  work_type_id INTEGER REFERENCES work_types(id),   -- NULL = no fit / list empty
  confidence   REAL,
  status       TEXT NOT NULL,      -- 'auto' | 'corrected' (corrected = locked)
  summary      TEXT,               -- one-line LLM description
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL
)

block_tags (block_id, tag)         -- search/filter only, never totals
```

- Exactly **one project + one work type per block**: each axis partitions
  time, so totals sum to 100%. Ambiguity → split time or use tags, never
  shared labels.
- `corrected` = locked forever; the classifier never touches it (§6).
- Merges are tombstones: re-proposed duplicate names resolve to the survivor
  (following chains). Renames/merges = reference surgery, no LLM call.
- Project-set changes re-label **uncorrected** blocks from the last 14 days.
- **Evidence is a query, not a table:** block evidence = signals overlapping
  the block's time range (view `block_evidence_v`). Re-add a stored table
  only if the classifier ever selects/weights signals.

#### Projects vs. work types vs. tags

Independent annotations that meet only inside a block; cross-questions
(bottleneck = project × work type) are aggregations, not stored relationships.
AI freedom per axis is inversely proportional to the damage a wrong AI does:

| | **Projects** | **Work types** | **Tags** |
| --- | --- | --- | --- |
| Question answered | Where did time go? (outcome) | What kind of labor? | What else is worth remembering? |
| Created by | AI proposes (born `proposed`) + user adds | Human only; starts empty | AI, freely; no vocabulary table |
| AI's role | Pick existing or propose new | Select one from active list; inventing impossible | Invent liberally; as many useful tags as fit |
| Human's role | Confirm, rename, merge, archive, add | Own the vocabulary (add/rename/re-describe/archive) | Edit per block |
| Edits reach the AI via | Prompt rebuilt each run; 14-day re-label on changes | Prompt rebuilt each run; `description` teaches synonyms | n/a |
| In time math | Yes — one per block | Yes — the bottleneck axis | Never |
| Use cases | Time by project, timeline | Bottleneck ranking, "editing time overall" | Search: "capcut", "shorts", "ep12" |
| Cost of AI mistake | Duplicate; one merge fixes | Would split bottleneck math — hence no freedom | A search misses |

**Work-type cold start (no seed list):**

- Day 0: capture starts; classification runs with `work_type_id = NULL`.
- Day 1–2: `work-types suggest` (later its MCP tool, so every client gets
  the same answer) proposes ~8–12 types with descriptions from real
  activity and stores nothing; each one the user approves is added through
  `work-types add` / `add_work_type`.
- First empty → non-empty transition: one-time **bootstrap re-label** of auto
  blocks (the only exception to deferred relabel-on-type-change).
- The **nudge** in `get_recording_status` and reviews ("no work types yet…")
  is the entire onboarding mechanism; the empty table is the onboarding state.
- NULL-project / NULL-type blocks are excluded from bottleneck ranking.

### 3.4 Layer 3: reviews and suggestions

Generated and stored by the backend so every client sees the same output.

```sql
reviews (
  id           INTEGER PRIMARY KEY,
  week_start   TEXT NOT NULL,      -- Monday, local time
  trigger      TEXT NOT NULL,      -- 'scheduled' | 'on_demand'
  generated_at TEXT NOT NULL,
  body         TEXT NOT NULL       -- JSON: range, totals, bottlenecks + evidence, narrative
)

suggestions (
  id         INTEGER PRIMARY KEY,
  review_id  INTEGER NOT NULL REFERENCES reviews(id),
  title      TEXT NOT NULL,
  evidence   TEXT NOT NULL,        -- JSON: block ids, hours, recurrence (display-only)
  workflow   TEXT NOT NULL,        -- the automation, for a human to judge
  runnable   TEXT NOT NULL         -- paste-ready prompt or Claude Code command
)
```

- **Snapshots, not deltas:** every generation recomputes the whole week from
  current blocks; no cursor. Mid-week on-demand = Monday-to-now.
- **Never overwritten:** rows per week coexist, ordered by `generated_at`;
  `body` is frozen. Trends are answered from blocks, never across bodies.
- **Suggestions are rows** (future status/dismissal needs addressable ids).
  `workflow` = read and judge; `runnable` = execute as-is; separate columns
  because clients render them differently.

### 3.5 Bookkeeping

```sql
ingest_progress (
  source        TEXT PRIMARY KEY,
  position      TEXT NOT NULL,     -- opaque to the store; the source encodes it
  settled_until TEXT,              -- UTC; the source's data is complete up to here
  advanced_at   TEXT NOT NULL      -- when progress last moved
)
observation_lengths (
  source          TEXT PRIMARY KEY,
  longest_seconds INTEGER          -- at least the source's longest observation; NULL = unknown
)
classification_runs (id, started_at, finished_at, range, model, status, error)
```

- **Progress is opaque and moves only with a batch.** `position` is whatever
  the source needs to resume (ActivityWatch: a UTC timestamp; each spool
  stream: the time of its latest stored record, also its `settled_until`,
  since finished files are read oldest first and removed once stored). Only
  `insert_observations` writes it, in the same transaction as the batch,
  either advancing it (incremental ingest) or setting it only if the source
  has none (backfill's last chunk). Status's freshness and gap window and
  backfill planning read `settled_until`; nothing outside the source's
  adapter decodes `position`.

- **The longest observation bounds reads from below.** `insert_observations`
  raises a source's `longest_seconds` in the batch's transaction, and the
  status reads of a window start their index range that far before it, so
  their cost follows the window rather than all of history.

- Two separate frontiers on purpose: ingestion and classified time move
  independently; a blocks-derived watermark would re-classify fully-AFK
  ranges forever.
- `classification_runs` doubles as the LLM audit log.

## 4. Ingestion

Adapter contract: _the adapter pulls raw observations from the stored
position and supplies a projector per stream; the runner writes
`observations` + their `signals` + the new progress in one transaction._
Idempotent via `(source, source_id)`.
Only adapters know payload dialects; everything downstream reads `signals`.

- An adapter (`sources/contract.py`) is a `Source`: `streams()` names the
  streams it feeds (ActivityWatch: `aw-window`, `aw-afk`, `aw-web`; the
  capture spool: `ax-text` and `screenshot`), and `pull_after(stream, position, now=)` returns
  a `Pull`: settled observations, a held-back count, the new `position`
  (`None` leaves progress as it is) and `settled_until`, plus three fields a
  file-based source needs: `rejected` (records it could not use and skipped),
  `more` (pull again in this poll) and `after_commit` (a step `commit_pull`
  runs once the batch is committed; the spool removes the file there). A
  *stream* is what the store calls a source. Failures raise
  `SourceUnavailable` (`AWError` and the spool's `SpoolError` are ones).
- Every adapter names `projectors`: for each stream it can ever feed (not only
  the ones it feeds now), a function from a stored payload to its `Signal`, or
  `None` for no signal (AFK). An adapter keeps it on the class, so
  `rebuild-signals` can use it without connecting to the source.
  `projector_for(sources)` (`sources/projection.py`) routes an observation to
  the projector of the adapter claiming its stream; two adapters claiming one
  stream differently are refused. The store calls that projector on each
  newly inserted row (re-read duplicates are never projected) and on every
  row at rebuild, in observation-id order: one seam, the same input.
- `reproject_signals(conn)` rebuilds through the known adapters
  (`KNOWN_SOURCES`). An observation whose source no adapter claims raises the
  store's `UnclaimedSource`, and the commit step refuses a pull holding an
  observation from another stream (`StrayObservation`). At ingest either one
  rolls back that stream's batch and is reported as an `ADAPTER` failure;
  other streams and sources go on, and `--watch` keeps polling. A rebuild
  checks every stored source against the claims before projecting anything
  and aborts with signals unchanged; it is never counted as a malformed
  payload.
- A `HistorySource` also supports backfill: `parts`, `history_start`,
  `history_before` (planning facts) and `pull_range(stream, start, end, now=)`.
  Sources with nothing to backfill (the spool) implement only `Source`.
- The runner is source-agnostic. `poll(conn, sources)` (`sources/runner.py`)
  reads every stream of every source, one commit per pull, pulling again
  while a pull says there is `more`; an unavailable source skips the rest of
  its streams and others continue; a busy database ends the cycle; other
  database errors propagate; two sources feeding one stream are refused.
  `watch` repeats it every 60s (injected clock for `now`,
  monotonic timer and sleep for pacing). `run_backfill(conn, source, plans)`
  (`sources/backfill.py`, beside the planning)
  commits chunks oldest first, reports incomplete chunks, and sets a stream's
  first progress in its last chunk's commit (from the first incomplete
  chunk's pull, else the last one), only if the plan covers all its history;
  any failure or Ctrl-C stops it and is reported with what committed.
- The CLI constructs the clients, adapters and connection and passes them in.

### 4.1 ActivityWatch adapter

- Polls `http://127.0.0.1:5600/api/0` every 60s **[proposed]**; window, AFK,
  Chrome buckets. Read-only toward AW.
- Settled-events rule (§3.1) handles AW growing the current event.
- **Zero-history installs are the baseline.** `backfill` (ingesting existing
  AW history) is a one-time command for Brandon's install, not a product
  feature.

### 4.2 Capture agent (Swift)

Separate Swift CLI, login-launched: TCC permissions attach to a stable signed
binary; AX / ScreenCaptureKit / Vision are native. Deliberately dumb —
observe, write spool files, repeat; all intelligence stays in Python.
The AX and screenshot mechanics are built. The image numbers and the dedup
settings are provisional until they are measured on real screens (#38).

- Identity: a windowless `.app` at a fixed path, signed with a self-signed
  certificate so the Accessibility grant survives rebuilds; started by its
  own LaunchAgent from M2.
- A capture is an instant (`started_at = ended_at`).
- Triggers: app switch, window switch, window-title change + 30s heartbeat
  while active; one-second settle delay, at most one capture per second.
- Silent when idle, locked or asleep. Idle is macOS's own
  seconds-since-last-input (threshold configurable, default 180s); the agent
  never reads ActivityWatch. `aw-afk` stays the only source of attended time.
- AX text: focused-window tree walk, content roles only, 50 KB cap with the
  full length and a cut-off flag recorded, 0.25s per-call and 2s per-window
  timeouts. Full text and its hash are written on every capture, changed or
  not. Secure fields (`kAXSecureTextField`) always skipped.
- Denylist: listed apps (by bundle id or a prefix of it) produce an
  "excluded" record with no text, and so do private browser windows and
  password-manager pages.
  `pause` / `resume` each write a record. Both make the gap explained, not
  unobserved.
- Sleep and wake: the agent writes a `slept` record from macOS's will-sleep
  notification, synchronously before the Mac sleeps, and a `woke` record from
  did-wake when it recorded that sleep. Both are instants with no app, window,
  text or screenshot, in record format version 1. Neither is written while
  capture is paused, since the pause already explains the time. Window text
  records are written one at a time, and a capture or excluded record is
  written only if the Mac is still awake at that moment, so none lands after
  the `slept` record. In `status` coverage a `slept` record explains the time
  until its `woke`, or, if that was lost to a crash or power loss, until the
  next record or the first `aw-afk` active stretch after it, whichever comes
  first. Ingest stores both as observations, with a signal whose extras name
  only the kind.
- Upgrade order: update the backend before installing an agent that writes
  `slept` and `woke`. An older backend stores a file's other records, counts
  these lines as unusable and sets the file aside in `spool/unreadable/`, so
  they are kept on disk but never stored.
- Screenshots: every capture takes one, in the same tick, right after its
  capture record is written, of the focused window only: a ScreenCaptureKit
  still of the on-screen window whose frame matches the accessibility frame
  of the app's focused window (within 2 points; the title breaks ties).
  Exclusions, pauses, idle, lock and sleep give no capture and so no
  screenshot; `screenshots: false` in the config writes no screenshot records.
  Pause, presence, app and title are checked again before the picture.
- Each capture gets exactly one `screenshot` spool record, naming its capture
  and carrying the capture's time, with a status: `kept` (a new image saved),
  `duplicate` (matches its window's last kept image), `secure-field` (the
  focused element is a password field, by role or subrole; no picture),
  `no-permission` (ScreenCaptureKit refused for want of the Screen Recording
  grant) or `failed` (anything else, including a password check with no
  answer). The system-wide secure-input flag is not used: some apps leave it
  on.
- Images: JPEG, long edge 1440 px (never enlarged), quality 60, saved as
  `screenshots/<local yyyy-MM-dd>/<record id>.jpg` beside the database
  (folders `0700`, files `0600`) before recognition is queued. Nothing is
  deleted; an image left without a record by a crash or a refused write is
  accepted. Budget: 150 MB for a normal day. All three numbers are
  provisional.
- Dedup, per window (the ScreenCaptureKit window id plus the title), against
  the last kept screenshot of each of the 12 most recently seen windows, in
  memory only. Each screenshot is shrunk to a small grey, box-averaged
  thumbnail, one pixel per 9x9 points of the window, so a line of text covers
  about as many thumbnail pixels at any window size. It is a `duplicate` when
  fewer than a set number of thumbnail pixels (default 6) differ by more than
  24 grey levels from the window's last kept thumbnail, and that kept
  screenshot is 0 to the keep-after limit old (default 10 minutes). So a static
  screen saves at most one image per keep-after limit while its text is read,
  and at most two while recognition keeps failing (the kept image and one
  retry), and a typed line still counts as a change. A duplicate saves nothing, points at the kept image and
  copies its recognized text. Each record's `perceptual_hash` is its own
  screenshot's 64-bit difference hash, recorded for measurement only.
- Text recognition **in the agent**: every screenshot record goes through one
  first-in, first-out queue (`ScreenshotQueue`) with no length limit, on its
  own thread, so the capture thread never waits and records reach the spool
  in capture order, after their capture records. A `kept` record's saved JPEG
  is read by Vision (accurate, English, language correction on, lines in
  Vision's order, no positions or confidence) and cut at the window-text cap
  (50 KB) with the same length, hash and cut-off fields. One Vision call runs
  at a time, with a 10-second timeout per image; while a timed-out call has
  not returned, later kept images get empty text at once. A `duplicate` waits
  behind its kept record and copies its finished text. A failed or timed-out
  recognition still gives `kept`, with empty text, and the window's next
  screenshot is kept and read again, once: if that retry fails too, the
  window's screenshots are duplicates of it again, copying its empty text,
  until the keep-after limit.
- Stopping: on `SIGTERM` the agent stops taking captures, gives the queue
  until 5 seconds after the signal to write what it can, then writes no more
  screenshot records, finishes the open spool file, logs how many it dropped
  and exits, inside launchd's 20 seconds before `SIGKILL`. Dropped records
  are lost and their images stay; a crash or `SIGKILL` loses the queue the
  same way. A torn last line is dropped on the next start.
- Screen Recording permission: a picture taken is the evidence the grant is
  held; the system's preflight check is not trusted. Without it window text
  capture carries on, each capture's record says `no-permission`, and the
  agent posts one notification whose click opens the Screen Recording
  settings pane, again at most once every 24 hours while the grant is still
  missing. The time of the last one posted is kept in a file beside the
  database, so restarts keep the 24 hours; any picture taken clears it. When
  notifications cannot be posted, `status` is the only warning. The install
  script asks for the grant.
- Only text crosses to Python; images never leave the Mac. The backend reads
  `screenshot` records from the same spool files as `ax-text` and stores each
  verbatim. Its signal holds the app, the title, the first 10,000 characters
  of recognized text, and extras with the image path, image size, status,
  capture id and hash. `status` reports the screenshots from stored records
  only, never the folder: the last kept, counts by status today and in
  total, disk use summed from `kept` records' sizes (an orphaned image is not
  counted), and a warning when the newest records say `no-permission` and the
  newest of those is at most 5 minutes old; an older one is shown as plain
  information, so turning screenshots off or stopping the agent clears it.
  Coverage is still judged from `ax-text` records.
- Spool handoff: the agent appends JSONL (one record per line, UUID =
  `source_id`) to one open file and renames it to a finished name every
  minute. The backend reads only finished files, stores them, then deletes
  them; no offset cursor, since re-reading is idempotent. Both spool streams
  (`ax-text`, `screenshot`) read every file for their own records, and a file
  is deleted only once both have stored that same file (told apart from a
  later file of the same name by device, inode, size and mtime). Unusable lines are
  skipped and counted against the stream their kind names; a file with any
  unusable line, or that neither stream can read, is moved into
  `spool/unreadable/`, never deleted. A file only one stream failed to read is
  left for it to retry. The filesystem is the
  queue; backend downtime just accumulates files. While `update` holds
  deletion (8.5), stored files stay until the backend's first ok cycle.
- Risks: sparse AX trees in Electron/Chrome (screenshots are the complement;
  whether to set the apps' accessibility flag is measured in M2); periodic
  macOS Screen Recording re-confirmation (accepted; a lost grant shows as
  `no-permission` records, the reminder and the `status` warning); TCC
  needs a stable binary path + signature. Front-loaded at M2–M3 deliberately.

### 4.3 AFK: raw-only, three consumers

AFK gates and splits activity; it never describes it. Exactly three readers
of raw `aw-afk` rows:

1. Classifier windowing — fully-AFK windows skipped (no digest, no LLM).
2. Block assembly — any AFK window splits a block (`docs/adr/0001`).
3. Breakdowns — attended = signal intervals ∩ not-afk; responses report both
   `foreground_seconds` and `attended_seconds`.

Semantics: missing AFK data = coverage gap, never attendance; AFK undercounts
passive consumption (video-watching reads idle) — accepted for v1.

## 5. Classification: observations → blocks

Scheduled in the backend (freshness ~1 hour). AI clients never classify on
the fly; they read stored results.

1. **Windowing:** fixed 5-minute windows; digest per window from `signals`
   (apps + titles with durations, domains/URLs, cleaned text). Fully-AFK
   windows skipped.
2. **LLM labelling:** batch N windows per OpenRouter call (one model, text
   only). Prompt: project list (names + descriptions), active work-type list
   (names + descriptions), and the rule that a project is an outcome, never
   an activity kind. Returns per window: project (existing or new), work type
   (selected, never invented), tags (as many as fit), confidence, summary.
3. **Project proposal:** new names create `proposed` rows and label windows
   immediately; proposals resolve against archived names first (merge
   forwarding).
4. **Block assembly:** merge consecutive same-(project, work type) windows;
   any window that isn't labelled (AFK, unobserved, failed, capped) splits.
   Uncorrected blocks are rebuilt from stored window labels, never edited in
   place (`docs/adr/0001`).
5. **Write-back:** insert `status='auto'`; never touch `corrected` (§6). Low
   confidence → `project_id = NULL` (threshold default 0.5 **[value
   proposed]**); `work_type_id = NULL` when nothing fits or list is empty.
6. **Catch-up with a horizon:** classify the gap since the last successful
   run, capped at 14 days back (configurable). Older data is only classified
   via explicit `classify-backfill` — no surprise LLM burn.

Prompt injection is deferred by decision: v1 only validates output (strict
JSON schema; labels checked against known lists).

## 6. Projects and corrections

| Action | Effect |
| --- | --- |
| Confirm project | `status → confirmed`. |
| Rename project | Update `name`; references untouched; no LLM call. |
| Merge A into B | Tombstone + re-point blocks; no LLM call. |
| Add project | New `confirmed` row; appears in next classifier prompt. |
| Add / rename / re-describe / archive work type | Rename = reference surgery; description edits steer the next run; archive hides from prompt. Future classification only, except the bootstrap re-label (§3.3). |
| Correct a block | Set project / work type / tags; `status → 'corrected'`, locked forever. |
| Split a block | `split_block(block_id, at_time)`, snapped to 5-min grid; evidence follows automatically (it's a range query). |
| Project set changes | Re-label uncorrected blocks, last 14 days. |

- **Time edits in v1 = splitting only.** Splits can't create neighbor
  conflicts; boundary drags/merges wait for evidence they're needed.
- Users edit interpretation only; nothing writes to `observations`/`signals`.
- **Corrected lock enforced in the write statement** (`WHERE status !=
  'corrected'`, one transaction) — never check-then-write, or a correction
  landing mid-classifier-run gets overwritten. Human writes always win.

## 7. Weekly review and bottlenecks

- Week = Monday–Sunday local. Auto-generated at week end; on demand anytime
  (LLM-backed, exempt from 2s target). Generation runs classification
  catch-up first.
- While `work_types` is empty, reviews carry the onboarding nudge.
- **Stage 1 — deterministic (how big):** score each (project × work type)
  pair, **[proposed]** `hours × distinct days`, work blocks only (NULLs
  excluded). Same data in, same ranking out; numbers auditable against
  blocks.
- **Shortlist by materiality, not rank:** every pair clearing a floor
  (**[proposed]** ≥2h in the week, or ≥30 min on 3+ days), capped at ~15.
- **Stage 2 — AI (which are automatable):** LLM gets the shortlist with
  evidence; selects/orders the 1–3 worth suggesting; writes narrative +
  evidence/workflow/runnable. Constraints: no candidates outside the
  shortlist; every pick cites its evidence.
- Stage-1 ranking stored in `reviews.body`; picks become `suggestions` rows.

## 8. Interfaces

### 8.1 MCP tools (`/mcp`)

Read (bounded; summaries by default, evidence on request):

| Tool | Purpose |
| --- | --- |
| `get_recording_status` | Source freshness, coverage gaps, disk usage; onboarding nudge |
| `get_time_breakdown` | Time by project / work type / app / domain / URL; foreground + attended |
| `get_timeline` | A day's blocks in order |
| `list_projects` | Projects with status and totals (`status='proposed'` = approval queue) |
| `get_blocks` | Blocks by range/project, evidence on request |
| `get_weekly_review` | Latest or specified week's review + suggestions |
| `generate_review_now` | On-demand review (slow; runs the LLM) |

Write: `correct_block`, `split_block`, `confirm_project`, `rename_project`,
`merge_projects`, `create_project`, `add_work_type`, `rename_work_type`,
`archive_work_type`. Hard validation; returns the updated object. Tested in
Claude (direct) and ChatGPT (Secure MCP Tunnel).

### 8.2 REST (`/api/*`)

Same service layer, ~one route per MCP tool, plus UI needs (screenshot file
serving — localhost only). Swagger UI at `/docs` is the free admin tool until
the React UI exists.

### 8.3 Web UI (`/`)

React, static files served by FastAPI. V1 = Brandon's testing/viewing tool:
timeline, breakdowns, project management, block correction, review +
suggestions, status, disk usage, screenshot display.

### 8.4 Non-functional

- 2s target for SQLite reads (MCP + UI); LLM-backed actions exempt.
- LaunchAgents start backend + capture agent at login; immediate ingest +
  classification catch-up.
- Localhost only, no auth. Disk usage visible via status tool + UI.

### 8.5 Stable install

`computer-history install`, run from a checkout, sets up the stable install
in the live folder and starts the backend at login from it:

```
~/Library/Application Support/ComputerHistory/
  history.db, spool/, screenshots/, agent-config.json   # data: never moved or removed
  ingest-health.json       # {"cycle_at", "consecutive_failures", "failing_since", "last_success_at",
                           #  "last_error", "alerted_at", "sources_unavailable" (every failure was an
                           #  unreadable source)}, rewritten by ingest --watch after each cycle
  update-log.jsonl         # one JSON line per update, fallback, agent fallback and rollback; an
                           #  "updated" line carries the capture agent's outcome; status shows the
                           #  last whose action it knows (an older version's "agent rolled back"
                           #  line still clears an earlier agent fallback)
  installed-agent.json     # {"built_from": <full commit>, "installed_at": <ISO time>}: the commit the app
                           #  at ~/Applications/ComputerHistoryAgent.app was built from; missing = unknown
  spool-deletion-held      # placed by update: ingest keeps stored spool files until the backend's ok cycle
  watchdog.json            # the watchdog's last findings and what it notified, see 8.6
  .watchdog.lock           # held by a watchdog run, so two never overlap
  backups/
    daily/history-<YYYY-MM-DD>.db                    # one a day, the newest 7 kept
    pre-update/history-<local time>-<version>.db     # taken by update, never pruned with the dailies
    set-aside/history-<local time>.db                # the database a restore replaced, never deleted
  versions/<short commit>/
    venv/                  # built with uv on a uv-managed Python 3.12
    packages.txt           # uv pip freeze of that venv
    installed              # empty marker: the backend is complete
    ComputerHistoryAgent.app/   # the capture agent app for this version, signed, carrying its own
                                #  Contents/Resources/install-app.sh; never registered here
    agent-commit.txt       # the full commit that app was built from
  current -> versions/<short commit>
  previous -> versions/<short commit>                  # the version update or rollback left; one is kept
~/.local/bin/computer-history -> .../ComputerHistory/current/venv/bin/computer-history
~/Library/LaunchAgents/io.github.thewisepup.computer-history.ingest.plist
~/Library/LaunchAgents/io.github.thewisepup.computer-history.backup.plist
~/Library/LaunchAgents/io.github.thewisepup.computer-history.watchdog.plist
~/Library/LaunchAgents/io.github.thewisepup.computer-history.activitywatch.plist
~/Library/Logs/computer-history/backend.log, backup.log, watchdog.log, activitywatch.log
~/Library/Logs/computer-history-dev/computer-history.jsonl   # dev runs log here, apart from stable
```

- **One at a time:** `install`, `uninstall`, `update`, `rollback`,
  `install-agent` and a stable `restore` hold an exclusive `flock` on the live folder itself while they
  run; a second one exits 1 at once, saying another is running.

- **Release gate:** `stable/gate.py`'s `RELEASE_GATE` names the checks a
  commit must pass on its push run to `main` (`docs/agents/checks.md` says
  where each runs). Failed, missing, still-running and cancelled all
  disqualify. The lookup walks the newest 20 `main` commits through
  GitHub's public API, stopping at the first that passes; no token is needed,
  and `$GITHUB_TOKEN` is sent when set.
- **Agent install guard:** the capture agent's `scripts/install.sh` first runs
  `computer-history check-agent-install` (`stable/agent_guard.py`), passing
  `--force` on. It refuses unless the checkout is on `main`, clean, at
  `origin/main`, the gate's `CAPTURE_AGENT_GATE` checks passed on `HEAD`, and
  `current` is `HEAD` or a newer commit in the gate walk's list of `main`
  commits. Every unmet condition is listed with its fix; GitHub out of reach
  refuses; `--force` passes and lists what it skipped. It reads git (through
  the host adapter's `git_state`), GitHub and the `current` pointer, nothing
  else. After the build the script runs `computer-history install-agent` on
  the built app, which puts it in place through the host adapter's
  `install_agent`, the call `update` swaps the agent with.
- **Install** with no current version builds the newest passing commit with
  `uv` (`uv venv`, `uv pip install git+...@<commit>`, a smoke run of
  `computer-history --help`, `uv pip freeze`), writes the marker last and
  points `current` at it.
  Install does not build or deploy the capture agent; its first install is
  `capture-agent/scripts/install.sh`. A
  failed lookup, build or file write removes what it created, so nothing
  changes. With a current version it skips GitHub and uv and only repairs:
  the PATH link, the
  backend plist (reloaded: boot out, wait until launchd lets go of it, then
  bootstrap, retried while launchd answers busy).
- **Backend LaunchAgent:** `current/venv/bin/computer-history ingest --watch`,
  `RunAtLoad`, `KeepAlive`, `ThrottleInterval` 30s. Through `current`, a
  pointer switch plus a restart moves it to another version.
- **Daily backup LaunchAgent:** `current/venv/bin/computer-history backup`,
  `RunAtLoad` and `StartCalendarInterval` 03:00. launchd runs a time missed
  while the Mac slept on wake, and `RunAtLoad` covers a Mac that was off. The
  command takes the day's backup only when there is none yet: SQLite's online
  backup of the database (the backend keeps writing), checked with
  `PRAGMA integrity_check` before it is kept, then the oldest days past seven
  removed. The database only; screenshots are not backed up.
- **Restore** (`restore <day>` or `restore <file>`): for the live database it
  boots out the daily backup, the watchdog and the backend if they are loaded
  (loading them again if a boot-out fails), so no read connection of theirs
  makes it refuse. Holding the database's exclusive lock, so no
  other connection can open it meanwhile, it folds the WAL in and moves the
  file into `set-aside/` under the time; it refuses when anything else has
  the database open. It copies the backup in (integrity checked; the database
  moved back on failure) and loads the agents again. A restore into any other
  database, dev's included, never touches launchd.
- **Update** walks the gate as install does and only moves forward: it stops
  at `already up to date` when that commit is `current` or comes after
  `current` in the walk (older on `main`). Otherwise: decide whether the
  capture agent changed, by comparing the git tree hash of `capture-agent/` at
  the new commit with that at the installed agent's build commit
  (`installed-agent.json`; missing, unreadable or no app at the fixed path
  counts as changed); when changed, check for Swift (`xcrun --find swift`) and
  the signing identity (`security find-identity -p codesigning`); build it
  beside the current version; then build and sign the agent into the new
  version folder from a fresh GitHub export of the commit with that commit's
  own `scripts/build.sh`, or, unchanged, copy the installed agent's app
  (from the old version's folder when its `agent-commit.txt` names that
  commit, else from the fixed path) with its signature. A version folder
  still on disk that holds an app keeps it. A failed tree read, toolchain
  check, build, smoke or agent build, no network, or Ctrl-C here removes the
  new folder and changes nothing, with the backend still running. Next it
  boots the backend out; take the pre-update backup (the daily backup's
  function, kept apart); place the spool hold; point `previous` at the old
  version and `current` at the new; load the backend. A failure after the
  backup and before the switch removes the backup and the build and starts
  the backend again. Only the backend restarts. It then waits up to
  `--wait` seconds (600 by default, a monotonic deadline) for a cycle in
  `ingest-health.json` newer than the restart. An
  ok cycle removes the hold, swaps a changed capture agent (below), deletes
  the version `previous` named before (one previous is kept) and logs
  `updated` with the agent's outcome. A cycle that failed only because a source was
  unavailable (its `sources_unavailable`) is waited through; a
  wait that ends with the sources still down falls back with that reason. A
  failed cycle, a crash (launchd reports another process, or none, after it
  had one), no cycle in time, or Ctrl-C or SIGTERM during the switch or the
  wait falls back: boot out, `current` then `previous` put back, the backup
  restored (through restore, setting the database aside) only when the
  database's schema version is no longer the backup's, then the hold removed
  (kept when the new backend was not confirmed stopped), the backend loaded on
  the old version, a notification posted and `fell back` logged with the
  reason. The new version's folder is deleted only when its backend was
  confirmed stopped and both pointers went back. Ctrl-C and SIGTERM raise an
  interrupt from the build on; before the switch that undoes what update did
  and restarts the backend, and during a fallback or the last steps they are
  only noted, so those run to their end. Update exits 1 after a fallback, 130
  after an interrupted update.
- **Agent swap** (only when the agent changed, only after the ok cycle): copy
  the app at the fixed path into the old version's folder unless its
  `agent-commit.txt` already names the installed agent's commit, install the
  new version's app over the fixed path through the host, which runs that
  app's own `install-app.sh` (unregister, replace, register, confirm running
  with its retries, then ask for Screen Recording), and rewrite
  `installed-agent.json`. The swap time is when the script first registered the
  new app, after unregistering the old one, rounded up to the next second.
  Then wait for a record captured at or after the swap, stored or in the
  spool beside the live database (never
  `$COMPUTER_HISTORY_SPOOL`), read through two callables `cli/update.py`
  builds (the newest record's time and whether it marks a pause, why the
  database could not be searched if so, and aw-afk's active time between two
  times) on `sources/agent_health.py`'s reads status and the watchdog use, not
  the watchdog's verdict. A record of any kind verifies it; a newest `paused`
  record from before the swap, ActivityWatch unreachable or without an aw-afk
  bucket, aw-afk's stored spans unreadable, 120 active seconds without a
  record while the database can't be read (a schema newer than the running
  version reads, after a migration, so only the spool was seen), or
  under 120 active seconds within 600 wall-clock seconds
  (`AGENT_ACTIVE_SECONDS`, `AGENT_WAIT_SECONDS` beside the first-cycle wait)
  ends it installed, not verified. 120 active seconds with no record, a
  register or start failure (at once), or Ctrl-C or SIGTERM during the wait
  falls the agent back: the old version's app installed again through the new
  version's app's `install-app.sh` (old apps may carry none) without the
  Screen Recording request, and recorded
  (the record removed when its commit is unknown or it failed), the failed
  build and its note moved to `ComputerHistoryAgent.fell-back.app` and
  `agent-commit.fell-back.txt` in the new version's folder with the restored
  app and note copied into the usual slot (so a later swap never replaces
  it), `agent fell back` logged, a notification naming where the build is
  kept posted, each failure a problem while the rest run. The new backend,
  the pointers and the database stay. Update exits 3 after an agent
  fallback. When the installed app can't be copied into the old version's
  folder (the copy is staged beside it and renamed into place) or the host
  can't unregister the installed agent (`AgentNotUnregistered`, raised before
  anything changes), nothing was swapped: the outcome is `not swapped`, the
  cause a problem, with no fallback line or notification, and update exits 0.
- **Spool deletion held** (`store/spool_hold.py`'s `SpoolHold`): while
  `spool-deletion-held` sits beside the database, every ingest stores spool
  files as usual but deletes or sets aside none. `ingest --watch` removes the
  hold after a cycle with no failure, and the next cycle reads the kept files
  again (all duplicates, since `(source, source_id)` is unique) and deletes
  them. After a fallback the old version reads them again the same way, so a
  fallback loses no capture even when the backup is restored.
- **Rollback** points `current` at the previous version, then `previous` at
  the one it left (pointing `current` back if that fails, so both stay
  referenced), and restarts the backend: no network, no build, no backup
  restored. It first compares the database's schema version with the newest
  migration in the previous version's own package and, when that version
  cannot open it, refuses and names the pre-update backup to `restore` first.
  When that package's migrations can't be read, it refuses too.
  With no previous version it changes nothing.
- **Rollback leaves the capture agent** at the build `installed-agent.json`
  names and says so. A record kind or spool version the older backend doesn't
  read is an unusable line: ingest stores the file's other records and moves
  the file to `spool/unreadable/` (4.2), never deleting it, and rollback's
  output names that folder. Nothing reads it from there; once a version that
  reads it is current, moving the file back into `spool/` ingests it
  (duplicates are skipped). `--spool-reads` stays, hidden, only because
  versions from before this ask it of every version they build.
- **Watchdog LaunchAgent:** `current/venv/bin/computer-history watchdog`,
  `RunAtLoad`, `StartInterval` 60s, no `KeepAlive`. Its stdout goes to
  `/dev/null` and only its stderr (notifications posted, errors, config
  problems) to `watchdog.log`, so a run a minute doesn't grow the log.
- **ActivityWatch LaunchAgent:** `/usr/bin/open -g -b
  net.activitywatch.ActivityWatch` once at load, so ActivityWatch starts with
  the login session. `open` returns at once, so it is neither kept alive nor
  rerun; the watchdog reopens ActivityWatch after that.
- **Uninstall** boots out the stable install's LaunchAgents, waiting until
  launchd lets go of each, and removes them, the
  PATH link (only when it is the install's own), the pointers and `versions/`.
  Data and logs stay.
- **Host adapter** (`host/`): launchctl (`print`, `bootstrap`, `bootout` in the
  `gui/<uid>` domain), the GitHub lookup, the uv build, the capture agent
  (its source tree hash from GitHub's contents listing, the toolchain check,
  the build into a version folder, and the install over
  `~/Applications/ComputerHistoryAgent.app` by running the
  `Contents/Resources/install-app.sh` of the app the caller names (the newest;
  refused when it carries none), the script `scripts/install.sh` runs too,
  through `install-agent`:
  the old app's `uninstall` (its failure exits 3, which raises
  `AgentNotUnregistered`, everything left as it was), `ditto`, `install` (the
  time it prints first, rounded up to the second, is returned as the swap
  time, or the time it ended when it printed none), then up to three tries of
  waiting for launchd to show it running, each retry a `launchctl kickstart`,
  `uninstall` and `install` with a line on stderr (each stderr line of a
  successful run is logged as a warning), then the Screen Recording request
  unless skipped; any other failure raises `HostError` with the exit status
  and output), ActivityWatch's app
  (`pgrep -x -U <uid> aw-qt`, and the same `open` the login agent runs) and
  user notifications. Nothing else in the install or the watchdog reaches
  macOS or the network.

### 8.6 Watchdog

`computer-history watchdog` runs once a minute from its LaunchAgent. Each run
judges three subjects, notifies, and saves its findings to `watchdog.json`
beside the database, which `status` shows under "Stable watchdog".

| Subject | Problem when | Needs you active |
|---|---|---|
| capture agent | its newest record (stored, or still in the spool) is older than the threshold, by the same liveness `status` computes: aw-afk shows you active for over a minute since | yes |
| ActivityWatch | unreachable for longer than the threshold, or this host's AFK or window source has not advanced for longer than it, judged by the source's most recently advanced bucket (a dead or empty sibling bucket, or one answering an error, is ignored) | no |
| backend | the last cycle in `ingest-health.json` is older than the threshold: it is silent or dead. Recent cycles that fail make it "FAILING", which never notifies, since `ingest --watch`'s failure streak notifies of them | yes |

- **Active** means aw-afk, from stored spans plus ActivityWatch's newest
  event, shows you active for over a minute inside the threshold before now.
  With ActivityWatch down nothing counts as active, so only its own outage
  notifies.
- **Pause, idle, lock and sleep never notify.** A pause and idle are what
  liveness already says. Sleep and a stopped watchdog are handled by when
  silence starts counting: a run that follows the previous one by more than
  3 minutes resumes watching, and silence counts from no earlier than that
  run. After a wake every subject gets one full threshold to show it is
  alive; until then the finding is "cannot tell", which neither notifies nor
  clears. A backend whose cycles fail is running, so its finding is "FAILING"
  and clears a silent backend.
- **A database read that fails** (`sqlite3.Error`) makes the capture agent,
  and the backend unless its last cycle is fresh, "cannot tell" for
  that run. The state is still saved, and silence keeps counting from where
  it started.
- **Notifications:** a problem notifies at most once an hour per subject while
  it stays open, and a notified problem notifies once when it clears (whether
  or not you are active then). A clear resets the hour, so a second outage
  gets its own notification. A notification that fails to post is not
  recorded, so the next run tries again.
- **One run at a time:** a run holds `.watchdog.lock` (`flock`, not blocking);
  a run that finds it held exits quietly with code 0. The state is replaced
  in one step through `store.replace_atomically`.
- **Logging:** stdout (the findings) goes to `/dev/null` under launchd. A
  config problem or error goes to stderr, so `watchdog.log`, at most once an
  hour per distinct message (the state records when each was last logged);
  every run still shows it on stdout and in `status`.
- **Thresholds** live in the agent's config file, `agent-config.json` beside
  the database, under a `watchdog` object the capture agent leaves alone:
  `capture_agent_minutes`, `activitywatch_minutes`, `backend_minutes`, each 1
  to 1440, default 5. A bad value falls back to 5 and is logged as a config
  problem.
- **Reopening ActivityWatch:** when ActivityWatch is unreachable and its app
  (`aw-qt`) isn't running, the watchdog opens it, at most three times in any
  hour. When the app runs but the server doesn't answer, opening it again
  would only bring it forward, so the watchdog notifies instead. `pgrep`,
  `open` and `osascript` each get 10 seconds, apart from the build's 10
  minutes.
- **Repairing:** `install` run again leaves the ActivityWatch login agent
  loaded when its plist is unchanged, since reloading it would reopen
  ActivityWatch.
- **How a launchd-run process posts a notification.** The live adapter runs
  `/usr/bin/osascript` with `display notification`, passing the title and
  text as arguments to an `on run argv` handler, never spliced into the
  script. It ships with macOS, needs no extra install or signing, and works
  from a LaunchAgent in the `gui/<uid>` domain, which runs in the login
  session's Aqua session. The alternatives were weaker: `terminal-notifier`
  is an extra Homebrew dependency, PyObjC's `NSUserNotification` is
  deprecated, and `UNUserNotificationCenter` needs a signed app bundle (the
  capture agent's), which would tie backend alerts to the agent's manual
  reinstall and add a new permission prompt to it. Notifications from
  `osascript` are attributed to Script Editor. Expected, not yet proven on
  the real Mac: the first one may ask for permission, and Focus modes or a
  denied permission hide them while `osascript` still exits 0, so a post
  that "succeeds" can go unseen; `status` shows the same findings either way.

### 8.7 Status

`computer-history status` reads and never writes: it creates, migrates and
notifies nothing, and leaves the spool and the watchdog's state alone.
Everything down to "Backups" is the given database's own, read beside it;
the three "Stable" sections describe the stable install whichever profile
runs.

- **Ingest:** read from `ingest-health.json` beside the database, before the
  database itself: whether cycles fail and when the last one ran. While they
  fail, a banner opens the report. No file reads `no ingest --watch has
  reported yet`.
- **ActivityWatch:** the URL read and the sources found there, with a banner
  opening the report while it is unreachable.
- **Watchdog checks:** the watchdog's three findings (§8.6), judged as status
  runs by the watchdog's thresholds and printed in the watchdog's own words,
  the same lines as under "Stable watchdog"; nothing is notified or saved.
  While a watchdog runs beside the database, silence counts from when it
  began watching, so just after a resume a check can read `cannot tell: ...
  watched only since the watchdog resumed`; with none run in the last 3
  minutes (as in dev) the whole recent past counts as watched. An outage
  counts from the start the last watchdog run beside the database saved,
  stopped or not, or from now when none is saved, so it then reads `cannot
  tell: unreachable` until it outlasts the threshold.
- **Coverage gaps** are unobserved time, never idle, checked up to each
  source's settled-until time. `ax-text` captures are instants, so its gaps
  have their own rule: a record of any kind explains the minute on either
  side of it (twice the agent's 30s heartbeat); a pause explains the time
  until the next record; a sleep explains the time until its `woke`, or, if
  that was lost, until the next record or the first aw-afk active stretch,
  whichever comes first; a pause or sleep from before the range counts too.
  A stretch of 5 minutes or more that nothing explains is unobserved where
  aw-afk shows you active, and *cannot be judged* where aw-afk has no data.
  The range ends at the last stored record while the spool still holds
  records, otherwise now. `screenshot` coverage is not checked: it is judged
  from `ax-text`.
- **Capture agent:** `last capture` is the newest capture, stored or in the
  spool (excluded, pause and sleep records are not captures); whether it is
  alive is its watchdog check. `paused` is the newest record being a
  `paused` one. `app agreement` checks each stored capture in the coverage
  range against an `aw-window` span of this machine's buckets within 2s of
  it (the window watcher polls once a second): the same app, ignoring case,
  matches; otherwise it differs from the nearest span; with no span within
  2s it is counted apart. The three most common differing pairs follow, as
  app names only.
- **Screenshots** come from stored `screenshot` records only, through an
  index on status, capture time and image size, never the folder. A warning
  shows when a `no-permission` record is newer than every `kept` and
  `duplicate` record and at most 5 minutes old; once older, a `permission`
  line says when the grant was last recorded missing, as information.
- **Backups** are read from the files beside the database alone, with a
  warning when the newest daily one is older than yesterday. **Stable
  install** shows `current`, `previous`, the installed agent's build and the
  update log's last line it knows; **LaunchAgents** shows what launchd says
  of each, or one `cannot ask launchd` line; **Stable watchdog** shows
  `watchdog.json`, with a warning when it last ran more than 3 minutes ago.

## 9. Milestones

Moved to [milestones.md](milestones.md).

## 10. Open items needing a decision

1. **Screenshot numbers** (§4.2): image size (1440 px long edge), JPEG
   quality (60), the 150 MB daily budget and the dedup settings (6 changed
   thumbnail pixels at 9x9 points each, a tolerance of 24 grey levels, a
   10-minute keep-after limit) are provisional until measured on real
   screens (#38). Scope (focused window), cadence (each capture, 30s
   heartbeat), the password-field skip and same-tick capture are settled.
2. **Bottleneck numbers** (§7): formula `hours × distinct days`; materiality
   floor ≥2h or ≥30min on 3+ days. (Mechanism decided; values not.)
3. **Low-confidence threshold** (§5): default 0.5, configurable.
4. **AW polling interval** (§4.1): 60s.
5. **Partial-week breakdowns:** `get_time_breakdown` over any range suffices —
   confirm no separate tool needed.
6. **Review `body` JSON shape** (§3.4): range / totals / bottlenecks /
   narrative.
7. **`get_weekly_review` default:** serves the week's latest review.
8. **Empty weeks** (§7): still store a review ("no classified work") so a
   missing review always means a bug.
9. **Keep `reviews.trigger`** (the one defensible cut from the final audit;
   recommendation: keep).

Structural-but-unblessed (silence = consent): the proposed packages (§2).

## 11. Decision log

Context and rationale for decisions live here, not in the sections above.

- **2026-11-16 — initial draft.** Scope: capture agent and corrections in v1,
  one model, full rewrite. Architecture, milestones.
- **2026-11-17 — data model.** Two-layer `observations` + `signals`: one
  generic raw table keeps "new source = no schema change"; the typed signals
  layer centralizes payload knowledge in adapters and exists because
  normalization is computation (domain extraction, text hygiene), which SQL
  views can't do well. Signals PK = observation id so rebuilds can never
  dangle references. Wipe-and-rebuild beats per-row mapping versions at this
  scale. `extras` write-only so per-source JSON never leaks back into
  consumers. AFK stays raw: it's a state that gates content, never content —
  putting it in signals would tax every content query with a filter.
  Corrections = relabel + split only: splits can't create neighbor conflicts;
  drags/merges repartition the day and wait for evidence of need.
- **2026-11-17 — Layer 2.** Work types are a curated closed vocabulary (AI
  selects, never invents) because their value is comparability — LLM-coined
  near-duplicates ("coding"/"programming") would silently split bottleneck
  math. Projects are the opposite: an open set the AI proposes, because
  discovering them is the product. Tags are structurally excluded from time
  math, so AI freedom there is costless. `description` on work types is how
  the user teaches synonym absorption. AI-proposed types, consolidation
  suggestions and relabel-on-type-change → PRD Later.
- **2026-11-17 — onboarding.** Zero-history install is the baseline
  (Brandon's AW backfill is a one-time convenience). No seed work types: a
  seed is someone else's taxonomy. AI proposes from real data after a day or
  two of capture, conversationally via MCP read tools + `add_work_type`;
  human approves; bootstrap re-label heals the typeless backlog. A day-0
  interview was rejected: self-reported taxonomies are the problem the
  product corrects. The empty table is the onboarding state (nudge), so no
  wizard or state machine exists.
- **2026-11-17 — final schema audit.** `block_evidence` table dropped: the
  classifier reads all signals in a window, so evidence is pure time overlap
  — a stored table was a cache adding rebuild/split machinery for zero
  information (re-add only if the classifier ever selects/weights signals).
  `projects.created_by` dropped: status already encodes provenance (AI-born =
  `proposed`); after approval origin changes no behavior. `confidence` kept
  for a future "review these first" UI. Settled-events rule resolves the
  contradiction between insert-only observations and AW's growing events.
  Classification horizon prevents a large first ingest from triggering an LLM
  burn. UTC-everywhere except local week/day boundaries (a UTC week boundary
  lands mid-Sunday locally). Lowercase naming kills case-variant duplicates.
  Corrected-lock lives in the write statement because the classifier is
  read-think-write and a check-then-write races a mid-run correction.
- **2026-11-18 — review engine.** Two-stage ranking: deterministic scoring
  answers "how big" (LLM-ranked magnitudes would hallucinate and drift);
  AI answers "how automatable" (hours × days can't tell meetings from
  automatable editing). Shortlist by materiality floor, not top-N: a fixed
  rank clips material pairs in dense weeks and passes junk in sparse ones;
  with a floor, nothing meaningful can be excluded. Reviews are full-week
  snapshots (deltas would make "the review of week X" depend on trigger
  history); never overwritten so corrections can't rewrite history. Block
  assembly confirmed; tags uncapped; low-confidence → NULL project.
- **2026-11-18 — milestones.** Ingestion-first ordering: classifier built
  once against the full signal set (no prompt rework when text arrives),
  data accumulates as an eval corpus, TCC risk front-loaded while a pivot is
  cheap. Accepted cost: later aha moment; mechanical value (breakdowns,
  attended time) ships early. Swagger `/docs` is the admin tool until React.
  "What needs approval?" = `list_projects(status='proposed')` + work-type
  nudge; no new tool. URL layout (`/api` + `/` + `/mcp`) accepted.
- **2026-11-18 — M2 capture agent.** Self-signed certificate: an ad-hoc
  signature changes with every build, so TCC would drop the grant each time.
  The agent's LaunchAgent moved from M4 to M2 because a terminal-launched
  binary borrows the terminal's grant and proves nothing about its own.
  Native idle detection instead of reading AW: same macOS idle timer, a few
  lines, and no dependency on AW being up. Hash-skip dropped: the storage
  saved is small next to screenshots, and markers force every reader to look
  back for text that may be lost; full text plus a hash keeps every record
  self-contained and lets later stages collapse duplicates. Cap raised to
  50 KB (keep raw, trim later) with cut-offs recorded; signals keep 10,000
  characters because they are rebuildable. Finished-file handoff replaced the
  (file, offset) cursor: the backend never reads a file being written, so no
  byte position or partial-line handling is needed, and unique `source_id`
  makes re-reading harmless. Storage compaction (store-once, compression,
  retention) deferred until real sizes exist.
- **2026-11-19 — M3 screenshots.** The focused window only, so other windows
  are never recorded by accident, taken in the capture's own tick so text and
  picture describe one instant. A separate screenshot record per capture,
  rather than new capture fields, keeps the capture record and its readers
  unchanged and lets the record arrive after recognition with the capture's
  time. Password fields are detected from the focused element, since the
  system-wide secure-input flag stays on in some apps; a check with no answer
  takes no picture. Dedup compares thumbnails instead of the 64-bit hash,
  which could not see a typed line (0 bits differ), and a keep-after limit
  bounds how stale a window's image and text can get. The window key adds
  the ScreenCaptureKit window id to the title, because two same-titled
  windows otherwise swapped images and text. Every screenshot record goes
  through one FIFO queue so a kept record always reaches the spool before the
  duplicates that copy its text; a failed recognition stays `kept` so the
  record still points at its image. The thumbnail is sized by the window's
  points and the threshold is a pixel count, so a typed line counts as a
  change on a small window and on a wide display alike. A recognition timeout
  keeps one hung Vision call from stalling the queue, and the drain on
  `SIGTERM` fits inside launchd's 20 seconds before `SIGKILL`. Nothing is deleted: orphaned images are
  accepted rather than adding cleanup to the capture path. The grant is
  judged from pictures taken, not the preflight check, which can stay stale
  for the life of the process; the reminder's day starts only once a
  notification was really posted. Disk use is summed from records, not by
  measuring the folder, so only text crosses into Python; `status` reads them
  through a partial index to stay quick at months of records.
- **2026-11-22 — M5 charting.** Secrets are scrubbed in the signals
  projection, not in observations: detectors flag git SHAs, UUIDs and hashes,
  and a wrong scrub in raw deletes real text forever, while in signals it is
  fixed by a rule change and `rebuild-signals`, which also carries better
  rules back over all history. "Fix it once for every exporter" is kept by a
  test that only signals ever leave the Mac. Secrets in raw data on disk are
  their own follow-up (#149). Work-type suggestions became a built-in command
  rather than each user's assistant improvising them (reversing "no dedicated
  endpoint"), so onboarding is the same in every client and testable; it still
  stores nothing, so the AI never creates a type. The work-types CLI and the
  bootstrap re-label moved into M5 so its blocks carry both labels before M6.
  Evals (M5.5) and the REST API (M5.6) split out as their own milestones; the
  POC is deleted in M5.
