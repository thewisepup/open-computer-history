"""The computer-history command line.

app.py         the command table (one Command record per command: help, handler,
  |              arguments, database and install use), parser + dispatch, the log
  |              folder of the profile, and the install lock around the commands
  |              that change the stable install
  +-- ingest.py    one poll, or the --watch loop, through the ingest runner
  |                (ActivityWatch and the capture spool in one loop), with
  |                the ingest health file, the cycle's log record and the
  |                failure streak's notification after each cycle, and spool deletion
  |                held until a cycle completes while update asks for it
  +-- status.py    the status report formatted: the given database's ingest,
  |                freshness, coverage gaps, row counts, whether classification has its
  |                API key, its work types or their nudge, and backups, then the
  |                stable install's version and last update, its LaunchAgents and
  |                the watchdog's findings, or with --json the same report as one
  |                object through status_json.py (UTC ISO times, raw counts and sizes)
  +-- rebuild.py   rebuild-signals
  +-- backfill.py  plan, then ingest history chunk by chunk through the runner
  +-- install.py   install and uninstall the stable install, through the host adapter
  +-- agent_guard.py  check-agent-install: whether this checkout's capture agent
  |                may be installed by hand, the unmet conditions and their fixes;
  |                install-agent: the built app put in place and started
  +-- update.py    update (to the newest passing commit, falling back on its own)
  |                and rollback (to the previous version, if it opens the database)
  +-- backup.py    backup (the day's backup, the oldest past seven removed) and
  |                restore (a backup put in place, the backend, watchdog and daily
  |                backup stopped around it)
  +-- classifier.py  classifier set-key: the OpenRouter API key, typed without
  |                echo, stored in the profile's Keychain entry through the host adapter
  +-- classify.py  classify --once: one classification run with the profile's API key
  |                through the OpenRouter client, and its counts, tokens and cost as lines
  +-- classify_backfill.py  classify-backfill: a range past the horizon planned,
  |                asked y/N, then labelled under the run lock; --retry-failed
  +-- timeline.py  a local day's blocks and unlabelled stretches as lines, or with
  |                --json as one object (UTC ISO times, seconds inside the day)
  +-- work_types.py  work-types add (each --type opening a type its --definition,
  |                --includes and --not fill) and work-types list
  +-- logs.py      the JSON log's records, filtered, as text or raw lines
  +-- watchdog.py  one watchdog run: check, notify, reopen ActivityWatch, and its
  |                findings as lines
  +-- dev.py       dev build-db (a database of synthetic history from the dataset cache),
  |                dev record-replies (a real model's labels for a dataset, saved and scored),
  |                dev snapshot (the live database copied into the dev folder)
  +-- dev_eval.py  dev eval run (labelled windows sent to each model with the eval's own
        |          key, the score table as lines) and dev eval set-key (that key)
        |
profile.py (the first line: profile, version or checkout, database),
db.py and sources.py (unusable database / source messages, and the ActivityWatch
timeout status and the watchdog share),
key_prompt.py (an API key typed without echo, for both set-key commands),
formatting.py (durations, times, sizes, app names, plurals, "ahead of now", the
release-gate and database-copy lines, watchdog findings as lines, and the clock every
command reads)
"""

from computer_history.cli.app import COMMANDS, build_parser, main

__all__ = [
    "COMMANDS",
    "build_parser",
    "main",
]
