---
name: verify-spool-handoff
description: TLA+ model check that no spool record is lost between the Swift capture agent and Python ingest. Manual only. Use when a diff touches SpoolWriter.swift, capture_spool (adapter.py, spool.py), commit_pull, insert_observations or poll/watch (add a `[Gap]` call-out, don't run it), or when Brandon asks for a run or whether spool records can be lost.
---

# Verify the spool handoff

**Property.** Every record whose `SpoolWriter.append` returned is, at every
moment, either stored in `observations`, still on a complete line of
`open.part`, or in a finished `*.jsonl` file in the spool folder.

**Harm if it breaks.** A capture is silently lost. Nothing reports it, and
`status` cannot see the gap because the record never reached the database.

The model is `formal/spool/SpoolHandoff.tla`. TLC checks it over every
interleaving of agent steps, ingest steps, crashes and clock changes, within
the bounds in the configs.

## Does your change touch it?

The check is manual only: agents never run `formal/check.sh` on their own.
If the diff touches any of these files, add a PR `[Gap]` call-out naming them
and saying the model check has not been run, and leave the run to Brandon.

| Code | Model action |
|---|---|
| `capture-agent/Sources/CaptureAgent/SpoolWriter.swift`: `startIfNeeded` (lock, `last-finished` and folder scan seeding `lastFinished`) | `AgentStarts` |
| `SpoolWriter.append`, `dropUnfinishedLine` | `AgentAppends` (torn lines never count as records) |
| `SpoolWriter.finishLocked` (stamp `max(now, lastFinished+1)`, `saveLastFinished`, then `renamex_np` with `RENAME_EXCL`) | `AgentSaves`, then `AgentFinishes` |
| process crash or kill; launchd restart | `AgentCrashes` |
| `computer_history/sources/capture_spool/spool.py`: `finished_files` | `IngestLists` |
| `capture_spool/adapter.py`: `CaptureSpool.pull_after` (one `_listed` deque per stream, `_forget_all_but`, `read_file` and the file identity it returns, each stream keeping only its own records, `FileNotFoundError` -> `_drop`) | `IngestLists`, `IngestReads` |
| `sources/commit.py`: `commit_pull` (insert, then `after_commit`); `store/observations.py`: `insert_observations` (one transaction, `ON CONFLICT DO NOTHING`) | `IngestCommits`, then `IngestFinishes` |
| `CaptureSpool._stored_by` (mark the stream stored that file; finish only once every stream stored the same file), `_finish`, `spool.remove_finished` (check the identity read, then unlink by name), `spool.set_aside` (`os.link`, check the link's identity, then unlink) | `IngestFinishes`, `IngestUnlinksAside` (names never repeat, so the identity check always passes and is not modeled) |
| `sources/runner.py`: `poll`, `watch` (the same `CaptureSpool`, and its `_listed`, across cycles); `cli/ingest.py` (no lock between ingest processes) | `Ingests` constant, `IngestCrashes` |

Changes to record parsing, normalization, coverage, status or ActivityWatch do
not touch it.

## Run

```bash
formal/check.sh              # one_ingest and two_ingests, about 2 minutes on 18 cores
formal/check.sh --all        # every config, two_ingests_steady_clock too, about 6 minutes
formal/check.sh one_ingest   # one config, by name (an on-request config runs when named)
```

`two_ingests_steady_clock` runs only on request, because it alone takes about
4 minutes. Every behaviour it explores, `two_ingests` explores too; it tells a
two-ingest loss that needs no clock set back apart from one that does. It
matters (`--all`) when a change touches
how two ingest processes can interleave: the both-streams gate
(`CaptureSpool._stored_by`, `_forget_all_but`), removing or setting aside a
file, listing, `commit_pull`, `insert_observations`, `poll`/`watch`, or
`cli/ingest.py`. When a PR touches those, say in its `[Gap]` call-out that the
steady-clock config is the one to run. It is also run before the coverage
record moves forward.

The first run downloads TLC 1.7.4 and a Temurin 21 JRE, pinned by SHA-256, into
`~/.cache/computer-history/tla/`. Set `JAVA` to use another Java 11+. TLC's
full output for each config is in `formal/spool/out/<config>.out`
(gitignored).

Each config checks `TypeOK`, `NoLoss` and `NamesNeverRepeat`, and is expected
to pass. The script exits 0 only when every config passes:

| Config | Situation |
|---|---|
| `one_ingest` | 3 records (`r2` a screenshot record), 1 ingest process, agent crashes up to 2, ingest crash 1, clock may be set back |
| `two_ingests_steady_clock` (on request, `--all`) | 2 records (`r2` a screenshot record), 2 concurrent ingests, clock only moves forward |
| `two_ingests` | 2 records (`r2` a screenshot record), 2 concurrent ingests, clock may be set back |

Each ingest reads every file once per stream (`ax-text`, `screenshot`), and
a stream's read keeps only its own records. A file is removed only by the
ingest that has stored it for both streams, and only if both reads saw the
same file (the model's `gen`, the code's device, inode, size and mtime).
Without that gate, one stream's removal loses the other stream's records in
`one_ingest`.

Two reductions keep the run short without narrowing what is checked: `VIEW
ReadView` treats an idle ingest's read variables as absent (every read sets
them all before anything uses them), and the two-ingest configs declare
`SYMMETRY IngestSymmetry`, since the ingests are interchangeable and neither
invariant names one.

## Read a result with /statechart

Read every TLC result, pass or fail, with the pstack `/statechart` skill on a
copy of the spec and config in a scratch folder. It gives each violation's
shortest path in plain steps. Label the steps in the code's words: "ingest i1
reads the oldest listed file #1", "the agent renames open.part to finished
file #1". It needs TLC and Java, and it can reuse the jar and JRE that
`formal/check.sh` cached. The state space exceeds its 500-state chart budget,
so it reports bug paths only.

## Real bug or modeling error?

When a config gives an unexpected result:

1. Take the shortest path and replay it on the real code, one action per step.
   `test_a_later_file_under_a_stored_name_is_left_for_the_next_read` in
   `tests/unit/test_ax_text.py` shows how: two `CaptureSpool` instances, the
   test store, and `commit_pull`, with the agent's rename played by writing
   the file. If the real code does not lose the record, the model is wrong. Fix the model to match the code before you
   trust any result.
2. Check each step against the table above. A model step must be one
   indivisible step in the code: one syscall, or one SQLite transaction. If the
   code splits a step, split the action. If the model lets something happen
   that the code rules out, add the guard, and point to the code line that
   rules it out.
3. Never weaken an invariant, drop a config, or mark a config as expected to
   fail to make a result pass. A real violation is a finding: report it with the path in the
   code's words. Do not change product code unless the user asks.

## Update the model for an intended change

Mirror the code change in the matching action, and say in the PR that the
model changed and has not been rerun. If the change adds a new step that can
interleave (a new syscall on the spool, a second transaction), it needs its
own action.

## Fixed finding: a reused file name lost a record

Until the agent saved `last-finished`, two ingests plus a wall clock set back
could delete a finished file neither of them read: ingest A removed
`20261118T090100.000Z.jsonl`, the restarted agent found the folder empty,
finished its leftover `open.part` to that same name, and ingest B, finishing
its earlier read of the old file, unlinked the new one. Two changes close it:
the agent writes each name to `last-finished` before the rename and starts
from it (`NamesNeverRepeat` checks no name repeats), and ingest removes or
sets aside a file only while it still has the identity it read.
`aRestartNeverReusesTheNameOfAFileTheBackendRemoved` (Swift) and
`test_a_later_file_under_a_stored_name_is_left_for_the_next_read` (Python)
replay it.

## What is not covered

- Power loss or kernel panic. `append` does not fsync, nor does the write to
  `last-finished`. Only a process crash is modeled, in which the OS keeps
  written bytes and the short `pwrite` to `last-finished` lands whole.
- `last-finished` deleted or garbled by something other than the agent. The
  agent then falls back to the newest finished name, and ingest's identity
  check catches a reused name unless the reuse falls between its check and
  its unlink.
- Torn lines. The model trusts `dropUnfinishedLine` to strip a torn tail
  before every append and rename. A torn line is never an acked record.
- A read that fails (`OSError` other than missing) is not modeled. In the
  code (`_unreadable_by`) the file stays for the failing stream to retry while
  any stream has stored it or any stream has yet to fail on it; only a file
  every stream failed to read in one process is set aside unstored, by
  design, which `NoLoss` would count as a loss. Also not modeled: `SpoolError`
  on unlink (`_stuck`) and folder permission changes.
- Directory listings and the agent's folder scan are treated as atomic
  snapshots.
- Order and duplication are not checked. Duplicates are impossible because of
  `UNIQUE (source, source_id)`. Ingest progress (`position`) is not modeled.
- Liveness ("every record is eventually stored") is not checked, only safety.
- Bounds: up to 3 records, 2 ingests, 2 agent crashes and 1 crash per ingest.
  The clock ticks from 1 to `MaxClock = 2`, and each agent crash moves it past
  every name used so far. A pass covers only these bounds.
- Assumption: a restart takes longer than file names ever run ahead of the
  clock. Names run ahead only when two finishes fall in one millisecond, and
  launchd restarts take seconds.
- Assumption: a later file under a name never has the same device, inode,
  size and mtime (nanoseconds) as the file it replaced; the model gives each
  finished file a new generation.
- Which records are screenshot records is fixed per config (`Screenshots`),
  not chosen as the agent appends: choosing it multiplied the state space
  past what a check run can cover. Files holding both kinds, and files of one
  kind alone, still arise.

## Coverage record

Last confirmed that the model describes the code at commit `db73dda`, with every config (`formal/check.sh --all`); `one_ingest` and `two_ingests` were run again at `9743bad`, with the model and these files unchanged. Files:
`capture-agent/Sources/CaptureAgent/SpoolWriter.swift`,
`computer_history/sources/capture_spool/adapter.py`,
`computer_history/sources/capture_spool/spool.py`,
`computer_history/sources/commit.py`, `computer_history/store/observations.py`,
`computer_history/sources/runner.py`, `computer_history/cli/ingest.py`.

```bash
git diff --stat db73dda -- capture-agent/Sources/CaptureAgent/SpoolWriter.swift computer_history/sources/capture_spool/adapter.py computer_history/sources/capture_spool/spool.py computer_history/sources/commit.py computer_history/store/observations.py computer_history/sources/runner.py computer_history/cli/ingest.py
```

If that shows changes, re-read them against the table above. Move the commit
in this section forward only after you have confirmed that the model describes
the code at the new commit, and a run of `formal/check.sh --all` (by Brandon, or
at his request) gives its expected results there.
