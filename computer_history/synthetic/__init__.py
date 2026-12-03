"""Synthetic datasets: believable activity built through the real ingest path.

generate.py         the inputs (persona, scenario, tier, heavy, seed) -> one timeline
      |             persona.py: who the user is, as typed config, and a heavier user
      |             developer.py: the developer persona
      |             content_creator.py: the content-creator persona
      |             days.py: the ordinary days a persona lives through
      |             scenarios.py: what happens, placed on the ordinary timeline
      |             timeline.py: stretches and faults, in fixed UTC time
      |             spans.py: (start, end) spans merged, intersected and complemented
      |             seeds.py: one seeded random generator per part
      |
  renderer.py       what a renderer is: timeline -> one source family's raw data
  activitywatch.py  window, AFK and web buckets as the watchers leave them
      |             afk.py: the AFK spans aw-watcher-afk reports
      |             aw_api.py: the buckets served in process, as the real API
  spool.py          the capture agent's records, in finished one-minute spool files
      |             captures.py: the records the agent writes, by its schedule
      |             screenshots.py: the screenshot each capture takes, kept or a duplicate
      |
  build.py          render, then backfill and poll into a new database as far as each
      |             classification run had read each source, adding the timeline's work types
      |             and running each classification run, ending at a fixed now
      |             runs.py: the runs the faults call for (two hours into an ActivityWatch
      |             outage, the end of an unread spool, a tiny spend cap) and the final one
      |             answer_key.py: the fake model, labelling each window from the timeline's
      |             truth and naming a project from the request's list or proposing it
      |             replay.py: each window answered from the dataset's recorded model reply,
      |             whatever the prompt says, else from the answer key; scripted failures
      |             recordings.py: a real model's labels for one dataset by window start, as
      |             the committed file beside this package (recordings/) holds them
      |             record.py: the dataset built with a real model answering, its labels saved
      |             as the recording and scored against the answer key
  manifest.py       the true answers, from the timeline and never the database
      |             gaps.py: the stretches each source leaves unobserved, and explained gaps
      |             expected_classification.py: each window's outcome from what the sources
      |             report, its recorded or answer-key label, the blocks they make, and the runs
      |
  cache.py          built datasets per user, keyed by inputs and code, renamed into place
  devdb.py          a cached dataset copied out for local use, never over the live database
"""

from computer_history.synthetic.build import (
    DATABASE_NAME,
    MANIFEST_NAME,
    RENDERERS,
    BuildFailed,
    Dataset,
    backfill_feeds,
    build_dataset,
    build_timeline,
    poll_feeds,
)
from computer_history.synthetic.cache import (
    CACHE_ENV_VAR,
    CachedDataset,
    cache_root,
    cached_dataset,
    copy_dataset,
    dataset_key,
    open_cached,
)
from computer_history.synthetic.devdb import (
    OutputExists,
    OutputNotAFolder,
    make_dev_database,
)
from computer_history.synthetic.gaps import ExplainedGap
from computer_history.synthetic.generate import (
    HEAVY,
    PERSONAS,
    TIERS,
    DatasetInputs,
    InvalidDatasetInputs,
    generate_timeline,
)
from computer_history.synthetic.manifest import (
    CaptureCounts,
    Manifest,
    Totals,
)
from computer_history.synthetic.record import NothingRecorded, RecordedRun, record_replies
from computer_history.synthetic.recordings import RecordingUnreadable
from computer_history.synthetic.scenarios import SCENARIOS
from computer_history.synthetic.timeline import Fault, FaultKind, Stretch, StretchKind, Timeline

__all__ = [
    "CACHE_ENV_VAR",
    "DATABASE_NAME",
    "HEAVY",
    "MANIFEST_NAME",
    "PERSONAS",
    "RENDERERS",
    "SCENARIOS",
    "TIERS",
    "BuildFailed",
    "CachedDataset",
    "CaptureCounts",
    "Dataset",
    "DatasetInputs",
    "ExplainedGap",
    "Fault",
    "FaultKind",
    "InvalidDatasetInputs",
    "Manifest",
    "NothingRecorded",
    "OutputExists",
    "OutputNotAFolder",
    "RecordedRun",
    "RecordingUnreadable",
    "Stretch",
    "StretchKind",
    "Timeline",
    "Totals",
    "backfill_feeds",
    "build_dataset",
    "build_timeline",
    "cache_root",
    "cached_dataset",
    "copy_dataset",
    "dataset_key",
    "generate_timeline",
    "make_dev_database",
    "open_cached",
    "poll_feeds",
    "record_replies",
]
