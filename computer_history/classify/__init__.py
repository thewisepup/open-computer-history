"""The classifier: settled classification windows labelled through one seam to the model, and
the day's blocks read back.

    run.py       classify_once: refuse while signals are behind the projection version,
      |          then per local day (newest first, each oldest first) the windows without
      |          a ledger row, then those late data has reached (their old rows kept until
      |          replaced), each marked with its missing streams: decided without a call
      |          (afk, empty, unobserved) or labelled in batches of up to six, each call's
      |          row written to the call audit, each batch's ledger rows and rebuilt blocks
      |          written in one transaction; log records name the run and the call, never
      |          their text
      +-- windows.py  the settled span on the 5-minute grid (each working ActivityWatch
      |               stream's settled-until, finished spool files waiting, the 14-day
      |               horizon) and its missing streams (stalled streams, a dead capture
      |               agent, records still in the spool), the windows still to do, and what
      |               each holds: attended, AFK and unobserved time (captures standing in
      |               where there is no AFK verdict or window focus), apps ranked by
      |               attended time
      +-- digest.py   one window as text: its coverage header and apps with titles and domains
      +-- prompt.py   one call's request: the rules, confirmed projects and work types
      |               (each type's line from work_types.py), then fenced under a tag new
      |               for every call, proposed projects by handle (#12), descriptions
      |               the model wrote, and the digests
      +-- labels.py   the reply's strict schema, and its validation into window labels:
      |               rejected whole when a window is missing, repeated or unknown, or a
      |               project is neither listed, "new" nor "none"
      +-- proposals.py
      |               each label's project: none below confidence 0.5, a listed one, or
      |               a "new" name checked against the name rules and resolved on its
      |               match key (through merges, archived ones too), else stored as a
      |               proposed project while the run has made fewer than 3
      +-- client.py   ModelClient (the Protocol): a request (messages, a strict JSON
      |               schema, an output-token cap) -> the reply's text with the tokens
      |               and cost OpenRouter reported (also carried by a failed call that
      |               reported them), ModelTimeout and ModelRateLimited among its
      |               failures; OpenRouterClient sends it over HTTPS with the model, the
      |               routing every call carries and a 120 s deadline on the whole call
      +-- api_key.py  the profile's Keychain entry (dev and stable apart) for the
                      OpenRouter API key, read, stored and checked for (without
                      reading it) through the host adapter; with no key,
                      classification is off

run_lock.py  one run at a time: a lock file beside the database, which a second run waits
             up to a minute for and then gives up, and which the OS lets go when a run dies
streak.py    each run counted on its own failure streak (a file beside the database):
             failed when no model call brought back a reply, ok once one did, neither
             when it made no call; the streak notifies after 3 failed runs in a row
frontier.py  for status: the last run, where settled time stops being classified, the
             windows still to do or why none are, and the failed windows no run tries again

timeline.py  one local day's blocks and its unlabelled stretches from the ledger, each
             counted only for its part inside the day
audit.py     the call audit: calls past retention pruned (by the command, before it needs
             the key), a call's prompt as its row stores it; one classification window's
             ledger row, deciding run and kept calls; the recent runs with their calls counted

work_types.py  the user's vocabulary: new work types checked (1-3 word names unique on the
               match key, one-line definitions, "not" naming known types, a prompt line of
               at most 300 characters) and stored together; each type's prompt line; the
               status nudge while none exist

Commands build an OpenRouterClient from the key and pass it down; tests pass the
scripted fake model kept beside the fake host adapter.
"""

from computer_history.classify.api_key import (
    API_KEY_ACCOUNT,
    API_KEY_SERVICES,
    NO_API_KEY,
    ApiKeyNotStored,
    api_key_set,
    read_api_key,
    require_api_key,
    store_api_key,
)
from computer_history.classify.audit import (
    CALL_RETENTION,
    RunAudit,
    WindowAudit,
    inspect_window,
    prompt_messages,
    prune_expired_calls,
    recent_run_audits,
)
from computer_history.classify.client import (
    CALL_TIMEOUT_SECONDS,
    MODEL,
    OPENROUTER_URL,
    PROVIDER_ROUTING,
    HttpAnswer,
    Message,
    ModelCallFailed,
    ModelClient,
    ModelRateLimited,
    ModelReply,
    ModelRequest,
    ModelTimeout,
    OpenRouterClient,
    Role,
    Usage,
    post_json,
)
from computer_history.classify.digest import window_key
from computer_history.classify.frontier import FrontierState, Unsettled, frontier_state
from computer_history.classify.run import RunReport, classify_once
from computer_history.classify.run_lock import RUN_LOCK_NAME, RunBusy, holding_run_lock
from computer_history.classify.streak import (
    FAILED_RUNS_BEFORE_ALERT,
    classify_counted,
    classify_health_file,
    classify_streak,
)
from computer_history.classify.timeline import DayTimeline, TimelineEntry, day_timeline
from computer_history.classify.windows import SourceHealth
from computer_history.classify.work_types import (
    MAX_PROMPT_LINE_LENGTH,
    WorkTypeNudge,
    add_new_work_types,
    work_type_nudge,
)

__all__ = [
    "API_KEY_ACCOUNT",
    "API_KEY_SERVICES",
    "CALL_RETENTION",
    "CALL_TIMEOUT_SECONDS",
    "FAILED_RUNS_BEFORE_ALERT",
    "MAX_PROMPT_LINE_LENGTH",
    "MODEL",
    "NO_API_KEY",
    "OPENROUTER_URL",
    "PROVIDER_ROUTING",
    "RUN_LOCK_NAME",
    "ApiKeyNotStored",
    "DayTimeline",
    "FrontierState",
    "HttpAnswer",
    "Message",
    "ModelCallFailed",
    "ModelClient",
    "ModelRateLimited",
    "ModelReply",
    "ModelRequest",
    "ModelTimeout",
    "OpenRouterClient",
    "Role",
    "RunAudit",
    "RunBusy",
    "RunReport",
    "SourceHealth",
    "TimelineEntry",
    "Unsettled",
    "Usage",
    "WindowAudit",
    "WorkTypeNudge",
    "add_new_work_types",
    "api_key_set",
    "classify_counted",
    "classify_health_file",
    "classify_once",
    "classify_streak",
    "day_timeline",
    "frontier_state",
    "holding_run_lock",
    "inspect_window",
    "post_json",
    "prompt_messages",
    "prune_expired_calls",
    "read_api_key",
    "recent_run_audits",
    "require_api_key",
    "store_api_key",
    "window_key",
    "work_type_nudge",
]
