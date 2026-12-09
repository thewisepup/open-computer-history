# Computer History

A local activity layer that records what happens on the computer and attributes it to projects and types of work, so any AI assistant can ask where time went.

## Language

### Capture and ingest

**Source**:
A system outside the backend that reports activity: ActivityWatch or the capture agent.
_Avoid_: Provider, integration, watcher

**Stream**:
One kind of activity a source reports, such as focused windows, AFK state, browser tabs, window text or screenshots.
_Avoid_: Bucket, feed, source (for this meaning)

**Capture agent**:
The program on the Mac that reads the focused window's text and takes its screenshot, leaving what it read in the spool. It observes and writes; it never interprets.
_Avoid_: Recorder, daemon, tracker

**Capture**:
One reading of the focused window at a single instant, taken by the capture agent. It has no duration.
_Avoid_: Snapshot, sample, event

**Window text**:
The text the capture agent reads from the focused window through Accessibility.
_Avoid_: AX text, content

**Screenshot**:
An image of the focused window taken by the capture agent. It never leaves the Mac.
_Avoid_: Frame, screen grab, snapshot

**Screenshot record**:
The spool record that says what became of a capture's screenshot: kept, a duplicate of one kept earlier, or not taken and why, with its recognized text.
_Avoid_: Frame record, image event

**Recognized text**:
The text read out of a screenshot by on-device text recognition.
_Avoid_: OCR text, image text

**Spool record**:
One entry the capture agent leaves in the spool: a capture, a screenshot record, an exclusion, a pause, a resume, a sleep or a wake.
_Avoid_: Event, entry, line

**Exclusion**:
A spool record saying a denylisted app, a private browser window or a password-manager page was in front, carrying no text.
_Avoid_: Skip, redaction

**Pause**:
A spool record marking that the user stopped capture on purpose; a **Resume** marks it starting again.
_Avoid_: Stop, mute

**Sleep**:
A spool record (`slept`) marking that the Mac went to sleep; a **Wake** (`woke`) marks it waking. Neither carries an app, a window or text.
_Avoid_: Suspend, standby, lid closed

**Spool**:
The folder where the capture agent leaves captures for the backend to collect. Anything in it has not yet been stored.
_Avoid_: Queue, buffer, inbox

**Live folder**:
`~/Library/Application Support/ComputerHistory/`, holding the real database, spool and screenshots the capture agent and the stable install use.
_Avoid_: Prod folder, real folder

**Stable install**:
The copy of the code in a marked version folder under the live folder's `versions/`; the only code whose profile is stable. `install` builds it from a commit that passed the release gate, and `current` points at the version in use.
_Avoid_: Release, production build

**Update**:
Moving the stable install's `current` forward to the newest commit the release gate passes, after a pre-update backup, kept only once the backend completes an ok cycle on it under the spool hold.
_Avoid_: Upgrade, deploy, release

**Fallback**:
What an update does on its own when the new version's backend crashes, fails its first cycle for a reason other than an unavailable source, completes none in time, or the wait is interrupted: the old version back as `current`, the pre-update backup restored only when the schema changed.
_Avoid_: Revert, auto-rollback

**Rollback**:
Switching `current` to the previous version by hand, keeping the version left as previous; no network, no backup restored, and the capture agent left as it is. It is refused when the database's schema is newer than the previous version can open, until its pre-update backup is restored.
_Avoid_: Downgrade, revert

**Installed agent**:
The capture agent app at its one fixed path, `~/Applications/ComputerHistoryAgent.app`, and `installed-agent.json` in the live folder naming the commit it was built from. Every version folder carries a copy of an agent app with the commit it came from; none is ever registered from there. With no record the installed agent is unknown, update counts it as changed, and `status` says `built from unknown`.
_Avoid_: Deployed agent, agent version

**Agent swap**:
Update installing a changed capture agent's app from the new version folder over the fixed path, after the backend's first ok cycle, then waiting for a record captured since. A record verifies it; no record during 120 active seconds, or an agent that never starts, is an **agent fallback**: the old version's app goes back over the fixed path while the new backend stays, and the build that fell back is kept aside in the new version folder as `ComputerHistoryAgent.fell-back.app`. When the installed app can't be kept in the old version folder or the installed agent can't be unregistered, the agent is **not swapped** and keeps running.
_Avoid_: Agent deploy, agent rollback (rollback is the command)

**Update log**:
`update-log.jsonl` in the live folder, one line per update, fallback, agent fallback and rollback; an `updated` line carries the capture agent's outcome, and `status` shows the last one that moved `current` and whose action it knows, and the last agent fallback until a later update installs or keeps an agent (or an older version's `agent rolled back` line, which this version still reads but never writes).
_Avoid_: Changelog, audit log

**Spool hold**:
`spool-deletion-held` beside the database, placed by an update: while it exists ingest stores spool files but deletes none, and the backend's first ok cycle removes it.
_Avoid_: Lock, freeze, pin

**Profile**:
Stable or dev, decided from where the running code lives. Dev is everything that is not the stable install; it uses `ComputerHistory-dev/` and is refused the live folder.
_Avoid_: Mode, environment

**Release gate**:
The named CI checks a `main` commit must all have passed on its push run before the stable install may hold it.
_Avoid_: Required checks, green build

**Agent install guard**:
The check the capture agent's install script runs before building: the checkout must be on `main`, clean, at `origin/main`, with the release gate's capture-agent checks passed, and the stable install at that commit or newer. `--force` skips it.
_Avoid_: Preflight, safety check

**Host adapter**:
The one seam to macOS and the network (launchctl, GitHub, reading a checkout's git state, building with uv, building and installing the capture agent, checking and opening ActivityWatch's app, posting a notification), live on the Mac and a fake in tests. Every notification goes through it, under one title, and `COMPUTER_HISTORY_NOTIFY=0` turns them off.
_Avoid_: System client, platform layer

**Daily backup**:
The copy of the database the backup LaunchAgent takes once a day (or after wake, when the day's run was missed) into `backups/daily/`, checked with SQLite's integrity check; the newest seven are kept.
_Avoid_: Snapshot, dump, archive

**Pre-update backup**:
The copy of the database an update takes before it switches versions, kept in `backups/pre-update/` apart from the dailies and named for the version that was current; a fallback restores it when the schema changed.
_Avoid_: Checkpoint, safety copy

**Restore**:
Putting a backup in the database's place, the current database set aside (never deleted); for the live database the backend, the watchdog and the daily backup are stopped around it.
_Avoid_: Revert, recover, rollback (for this meaning)

**Watchdog**:
The stable install's every-minute check that the capture agent, ActivityWatch and the backend are recording, which notifies Brandon of a problem and reopens ActivityWatch when it is down. It calls the backend a problem only when it has gone silent; failing cycles make it failing, which the failure streak notifies of.
_Avoid_: Monitor, health check, supervisor

**Finding**:
What one watchdog run, or `status` by the same rules, concluded about one subject: its verdict, the reason, and when the subject was last seen working.
_Avoid_: Result, alert, status

**Verdict**:
A finding's conclusion: ok (clears a notified problem), problem (notifies, at most once an hour), failing (the backend runs but its cycles fail: clears a notified problem, never notifies), or cannot tell (neither).
_Avoid_: Health, state, level

**Threshold**:
How long a watchdog subject may stay silent before its silence is a problem, set per subject in the agent's config file.
_Avoid_: Timeout, limit, baseline

**Watchdog state**:
`watchdog.json` beside the database, which each watchdog run rewrites while it holds the lock beside it: the run's findings, which problems it notified and when, its ActivityWatch reopens, and when it has watched since. `status` reads the stable install's copy and never writes one. An unreadable file starts the next run afresh.
_Avoid_: Watchdog log, watchdog cache

**Dev snapshot**:
A copy of the live database taken into dev's database by `dev snapshot`, read-only and while the stable backend keeps writing; the one read of live data dev is allowed. It never includes the spool or screenshots.
_Avoid_: Dump, export, clone

**Event**:
A stretch of activity with a start and an end, as reported by ActivityWatch.
_Avoid_: Capture

**Settled**:
Said of activity that its source will no longer change, so it can be stored.
_Avoid_: Closed, final, complete

**Observation**:
One piece of activity exactly as its source reported it. Never changed once stored.
_Avoid_: Raw event, log entry, record

**Signal**:
The cleaned, uniform reading of an observation's content. Can always be thrown away and rebuilt from observations.
_Avoid_: Feature, normalized event

**Scrubbed secret**:
A secret (an API key, token or password) replaced by a typed marker such as `[secret:api-key]` in a signal. The observation keeps the original; only signals ever leave the Mac.
_Avoid_: Redaction (the wider, later feature), masked

**Projection version**:
The number that says which projection (and scrubber) made the stored signals. When the code's is newer, `status` says to run `rebuild-signals`, and classification waits until it has.
_Avoid_: Mapping version, schema version (that is the database's)

**Ingest**:
Moving settled activity from a source into stored observations and signals.
_Avoid_: Import, sync

**Backfill**:
A one-time ingest of history that existed before this install was set up.
_Avoid_: Import, catch-up, classification backfill (that labels stored time)

**Progress**:
How far ingest has stored a stream, and up to when that stream is complete.
_Avoid_: Cursor, watermark, offset, checkpoint

**Ingest health**:
`ingest-health.json` beside the database, which `ingest --watch` rewrites after every cycle: when the last cycle ran, whether it succeeded and why not (and whether every failure was an unavailable source), when one last succeeded, and the failure streak. The watchdog, update's first-cycle wait and `status` all read it. It says nothing about coverage.
_Avoid_: Uptime, backend heartbeat, watch heartbeat (the capture agent's heartbeat is its own record)

**Failure streak**:
The run of attempts that failed in a row, kept in a health file beside the database. The watch loop's counts cycles in the ingest health: it notifies once it reaches five cycles, at most hourly while it lasts, and once when an ok cycle ends it. Classification runs keep their own beside it, notifying at three failed runs and at most daily. A notification never names the error.
_Avoid_: Outage, incident, error count

### Coverage and time

**Coverage**:
Which stretches of time a source actually observed.
_Avoid_: Uptime, health

**Unobserved**:
A stretch no source can account for. Never assumed to be idle or away.
_Avoid_: Idle, gap, missing, empty

**Explained gap**:
A stretch without text that a spool record accounts for, through an exclusion, a pause or a sleep.
_Avoid_: Unobserved (for this meaning)

**AFK**:
ActivityWatch's verdict that the user is away from the keyboard. A state that splits and gates activity, never content itself.
_Avoid_: Away, inactive

**Idle**:
The capture agent's own judgment, from macOS input time, that nobody is using the Mac, during which it captures nothing.
_Avoid_: AFK (for this meaning)

**Foreground time**:
Time some window or tab was in front, whether or not the user was there.
_Avoid_: Screen time, active time

**Attended time**:
Foreground time when the user was not AFK.
_Avoid_: Active time, engaged time

### Attribution

**Project**:
An outcome time goes toward, never a kind of activity. The AI may propose one; the user confirms, renames, merges or archives it.
_Avoid_: Category, activity, client, workstream

**Proposed project**:
A project the AI named that the user has not yet confirmed. Proposed projects are the approval queue. The model sees one only by its handle (`#12`), with its name and description inside the data fence.
_Avoid_: Draft, suggested project

**Proposal**:
The model naming a new project for a window, with a one-line description. It labels the project sharing its match key (a merged one's survivor; an archived one, which stays archived), or else becomes a proposed project. A name outside the rules (1 to 48 letters, digits, spaces and `-.&+'`), a fourth new project in one run, or a window under confidence 0.5 leaves the window Unassigned.
_Avoid_: Suggestion (that is the weekly review's), new project

**Match key**:
The form of a project or work-type name that uniqueness is checked on: lowercased, trimmed, with runs of spaces, `-` and `_` collapsed to one space, so "Computer-History" and "computer history" are one project. The name itself is shown as first written.
_Avoid_: Slug, normalized name, canonical name

**Merge**:
Folding one project into another, or one work type into another, so its name forever resolves to the survivor and every block moves to it, corrected blocks included.
_Avoid_: Combine, dedupe

**Work type**:
The kind of labor being done, from a closed vocabulary only the user owns. The AI selects one and never invents one. Each has a one-line definition, optional *includes* (other words for it) and optional *not* (the other work types it must not be taken for, kept as references so they follow a rename or merge).
_Avoid_: Category, activity type, task type

**Work-type suggestion**:
A candidate work type, with a definition, that the AI offers from real activity, or a proposal to widen an existing type to cover activity none fits. Nothing is stored until the user adds it.
_Avoid_: Proposed work type (work types have no proposed status), seed list

**Tag**:
A free-form label the AI attaches to a block for search. Never counted in time totals.
_Avoid_: Label, keyword

**Classification window**:
A fixed five-minute slice of time the classifier labels as one unit.
_Avoid_: Window (that word means an app window), bucket, slot

**Classification batch**:
Up to six consecutive classification windows labelled together in one call to the model.
_Avoid_: Chunk, group, page

**Digest**:
The summary of one classification window's signals that the classifier reads: its attended, AFK and unobserved time, then each app with its titles, site-and-path addresses and the window text and recognized text the window had not shown yet.
_Avoid_: Context, prompt

**Text budget**:
How many tokens of window text and recognized text one digest may carry, 2,000 by default, shared between apps by their time in front. Cut text is marked with how many tokens were dropped.
_Avoid_: Budget alone (that word suggests money: see Spend cap), context limit

**Data fence**:
The tags around every digest in one model call, with a random name drawn for that call, marking what lies inside as captured data and never instructions.
_Avoid_: Delimiter, quote block, sandbox

**Hint**:
One line before the digests naming the project and work type of the last window labelled in the half hour before the batch. The model may ignore it.
_Avoid_: Prior, context label

**Window label**:
The model's validated answer for one classification window: project, work type, confidence, summary and tags. It is stored on the window's ledger row, and blocks are assembled from window labels.
_Avoid_: Prediction, result, classification

**Classified frontier**:
How far classification has got, kept as a ledger with one row per classification window: its outcome (labelled, AFK, empty, unobserved, failed or capped), its missing streams, and its window label. A window with no row is still to do, and so is a failed one with window attempts left; redoing time means deleting its rows.
_Avoid_: Watermark, cursor, progress (that word is ingest's)

**Window attempt**:
One run's try at labelling a classification window, counted on its ledger row; a window is retried by later runs until its third. Within a run, a timed-out call or malformed reply is asked again once (a reply cut off at the output cap is not), then each window is asked alone, and a window still without a valid label, or one bad label in a valid reply (a blank `new` name above confidence 0.5 among them), spends the attempt as failed. When every call for a batch times out, the run ends and no attempt is spent, so an outage doesn't fail the backlog. A window taken again for late data whose redo fails keeps its old row and label, with the attempt counted.
_Avoid_: Retry count, try

**Stalled stream**:
A stream classification stops waiting for: an ActivityWatch stream whose settled-until hasn't moved for 2 hours while the watchdog says ActivityWatch stopped reporting, or the capture streams when finished spool files have waited 2 hours or the spool can't be read.
_Avoid_: Dead source, stuck, missing

**Missing stream**:
A stream a classification window was decided without, because it was stalled, the watchdog said the capture agent was dead, or its records were still in the spool. Kept on the window's ledger row; commands say "decided without".
_Avoid_: Missing source, gap, unobserved (that is a window's outcome)

**Late data**:
Observations of a missing stream inside a classification window, stored after the run that decided it. The next run takes that window again, keeping its old label until the new one is written; nothing else is reopened.
_Avoid_: Backfill, classification backfill, re-label (that is for a changed project set)

**Call audit**:
One row per model call, kept for 30 days: the exact prompt, the raw reply, the validation errors, tokens, cost and latency. `classify inspect` reads it back for a classification window; the log names a call only by its id.
_Avoid_: Call log, transcript, trace

**Run lock**:
The lock file beside the database that lets one classification run go at a time. A second run waits up to a minute for it, then gives up; the OS lets it go when the run holding it dies.
_Avoid_: Mutex, run row, busy flag

**Failed window**:
A classification window whose ledger row has outcome failed because no valid label came back for it. Status lists those with no attempts left.
_Avoid_: Error window, bad window, skipped

**Startup gate**:
The wait after a start or wake before any model call: until ActivityWatch has answered once and the spool holds no records from before it or the wake's own, for 30 minutes at most. After 30 minutes without ActivityWatch, windows are classified and marked as missing it.
_Avoid_: Warm-up, cooldown, grace period

**Start or wake**:
The newest moment the Mac came back: its newest `woke` record, stored or still in the spool, or when the running watchdog last started after a break. Stall clocks count only awake time, leaving out each stretch from a `slept` record to the next record or the watchdog's start.
_Avoid_: Boot, resume

**Readiness**:
What classification can take right now: whether the startup gate holds runs and until when, the settled span or why there is none (nothing settled, or all of it before the horizon), and in it the windows still to do and those late data has reached. A run and `status` read the same one, so status says a run is held exactly when the run waits.
_Avoid_: Frontier (that is the ledger), queue

**Block**:
A continuous stretch of time carrying exactly one project and one work type.
_Avoid_: Session, segment, entry, span

**Day timeline**:
One local day as `timeline` shows it: its blocks and its stretches of windows that were not labelled (AFK, unobserved, empty, failed), each counted only for its part inside the day. In the synthetic datasets, timeline means something else.
_Avoid_: Timeline (alone, for this meaning), agenda, report

**Unassigned**:
A block with no project, because the classifier was not confident enough, said no project fits, proposed a name that broke the rules, or proposed one after the run's proposal cap was reached.
_Avoid_: Unknown, uncategorized, other

**Evidence**:
The signals that overlap a block's time, shown as the reason for its labels.
_Avoid_: Sources, proof

**Correction**:
A user's setting of a block's project, work type or tags over a stretch of time. A corrected block is locked: the classifier never changes, overlaps or merges into it, and the uncorrected blocks a correction lands on are rebuilt around it when it is stored, keeping the labelled time on either side.
_Avoid_: Override, edit, fix

**Split**:
Cutting one block into two at a point in time; the only way a user changes a block's time.
_Avoid_: Trim, resize

**Re-label**:
The classifier labelling again the uncorrected blocks of the last two weeks after the user changes the project set.
_Avoid_: Reclassify, refresh

**Bootstrap re-label**:
The one-time re-label of every labelled window, over all history, that a run decided before it started, leaving out windows inside corrected blocks. Offered by the first `work-types add` (a declined one is offered again by the next), started at the next classification run, and done a local day at a time from the newest, after each run's fresh windows and within what the spend cap leaves once a day of fresh windows is kept back.
_Avoid_: Backfill, classification backfill

**Spend cap**:
The most the classifier may spend on the model: $20 a local calendar month, with a $2 limit on any one local day, both set in the agent's config file. Before each call, what runs started that day and month spent plus an estimate of the call is checked against both limits. At either limit classification stops until the next day or month; nothing already labelled is lost.
_Avoid_: Budget (the planned spend), quota, rate limit

**Capped run**:
A classification run that stopped making calls at a spend cap limit. It keeps what it labelled, still decides the windows that need no call, and marks the rest as capped windows.
_Avoid_: Throttled, paused run

**Capped window**:
A classification window a capped run left without a label because it needed a call. Once the cap no longer holds, the next run takes it again, or leaves it unlabelled past the horizon.
_Avoid_: Skipped window, deferred window

**Classification backfill**:
Labelling, on purpose, the classification windows older than the horizon that are still to do, with `classify-backfill`: it shows the range's windows and the most they cost, asks first, and runs under the same spend cap and run lock as the hourly run, newest day first.
_Avoid_: Backfill (that is the one-time ingest), catch-up, re-label

**Needs-you item**:
Something classification can't settle without the user: unlabelled time past the 14-day horizon (with the classification backfill command and its cost), or the spend cap hit in 2 of the last 3 months. Each notifies once and shows in `status` until it clears.
_Avoid_: Alert, warning, todo

**Labelled window**:
A classification window carrying the project and work type a person checked by hand, used to score models against. Real labelled windows come from the user's own history; synthetic ones are written for other kinds of work and audited.
_Avoid_: Gold, golden set, ground truth (the manifest is a synthetic dataset's truth)

**Planted check**:
A deliberately wrong suggested label hidden among labelled windows under review, to measure whether the reviewer is catching mistakes or only accepting.
_Avoid_: Honeypot, trap, canary

**Re-shown window**:
A labelled window shown again to label in a later sitting, at least a day on, to measure whether the reviewer labels it the same way twice.
_Avoid_: Repeat, duplicate

**Sitting**:
One run of the review page, from starting it to stopping it; planted checks are counted per sitting.
_Avoid_: Session (the saved state of a queue)

**Hidden project**:
A real project left out of the list a model is given during an eval, so its windows test whether the model says no listed project fits.
_Avoid_: Held-out project, unknown project

**Eval gate**:
A bar a candidate model must clear in the eval to be picked at all, whatever its accuracy: enough valid output, an endpoint with zero data retention and structured output, fast enough calls, and a projected monthly cost under the spend cap.
_Avoid_: Threshold, requirement

**Domain floor**:
The least project accuracy a candidate model must reach on the synthetic labelled windows of every kind of work (research, sales, design, operations), so the model picked isn't fitted only to the user's own work.
_Avoid_: Minimum score, cutoff

### Review

**Weekly review**:
A frozen account of one Monday-to-Sunday week: totals, bottlenecks and a narrative. A new one never replaces an earlier one.
_Avoid_: Report, digest, summary

**Bottleneck**:
A project and work type pair ranked by how much time it took across the week.
_Avoid_: Hotspot, time sink

**Shortlist**:
The bottlenecks big enough to clear the materiality floor, from which suggestions are picked.
_Avoid_: Top N, candidates

**Materiality floor**:
The minimum size a bottleneck must reach to be considered for a suggestion.
_Avoid_: Threshold, cutoff

**Suggestion**:
One concrete automation proposed in a weekly review, with its evidence, the workflow to judge and a ready-to-run prompt.
_Avoid_: Recommendation, idea, tip

**Nudge**:
The reminder, shown in status and reviews, that no work types exist yet (saying suggestions come after a few hours of activity until there is enough classified time to suggest from), or that more than a fifth of the last week fits none. It is the whole of onboarding.
_Avoid_: Onboarding prompt, wizard

### Synthetic datasets

**Synthetic dataset**:
A database of invented history built through the real ingest path, with its manifest. A persona, a scenario, a scale tier with its heavy factor, and a seed pick it, and the same four always give the same contents.
_Avoid_: Fixture, fake data, mock database

**Persona**:
Who a synthetic user is, as typed config: apps, sites, projects, daily rhythm and switch rate. It never decides what goes wrong.
_Avoid_: Profile, user type

**Scenario**:
What happens over a dataset's range: faults, extra sleeps and long AFK spans placed on the persona's ordinary timeline. It never changes who the user is.
_Avoid_: Case, story

**Scale tier**:
How many days a dataset covers: day, week, month or year.
_Avoid_: Size, scale

**Heavy**:
A factor that makes a persona a heavier user: faster switching, more text and weekends worked. The workday keeps its length.
_Avoid_: Stress mode, load

**Timeline** (synthetic datasets):
The source-neutral account of a dataset's range: stretches covering it end to end, plus the faults over them. Every renderer reads the same one.
_Avoid_: Schedule, script, event list

**Stretch**:
One span of a synthetic timeline: an app and window in front with the user present or AFK, or the Mac asleep. Elsewhere, stretch is a plain word for any span of time.
_Avoid_: Segment, block (that word means a labelled span), event

**Fault**:
A span of a timeline in which something goes wrong: ActivityWatch down, the capture agent down, Accessibility permission lost, capture paused, an app excluded, the spool left unread, or the spend cap reached.
_Avoid_: Outage (that is one kind), error, incident

**Renderer**:
Turns a whole timeline into one source family's raw data, the way that source really records it, and names the streams it feeds.
_Avoid_: Exporter, writer

**Manifest**:
The true answers for a dataset, computed from its timeline and never its database: time per app and domain, AFK, unobserved time, explained gaps, counts, and each classification window's outcome with the blocks it ends in.
_Avoid_: Snapshot, golden file, expected output

**Answer key**:
The fake model a synthetic dataset's build falls back to for windows with no recorded reply: it labels each window from the timeline's truth (the project and work type holding most of the attended time), never from the request's digest.
_Avoid_: Mock model, oracle

**Recorded replies**:
A real model's labels for one synthetic dataset, saved by window start in a committed recording by `dev record-replies`. The dataset's build replays them whatever the prompt or digest says, and asks the answer key only for windows the recording lacks.
_Avoid_: Cassette, fixture, request-hash cache (a prompt change would break it)
