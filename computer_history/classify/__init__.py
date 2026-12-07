"""The classifier: settled classification windows labelled through one seam to the model, and
the day's blocks read back.

    run.py       classify_once: refuse while signals are behind the projection version,
      |          wait while the startup gate is shut, then per local day (newest first,
      |          each oldest first) the windows without a ledger row (capped ones taken
      |          again), then those late data has reached (their old rows kept until
      |          replaced), each marked with its missing streams: decided without a call
      |          (afk, empty, unobserved) or labelled in batches of up to six, retried as
      |          the glossary's window attempt says (the run ending when every call for a
      |          batch times out), each call's row written to the call audit, each batch's
      |          ledger rows and rebuilt blocks written in one transaction; from the first
      |          batch that would cross the spend cap the run makes no call, marking
      |          windows that need one capped, with one notification per capped day or
      |          month; capped windows are taken again once the cap no longer holds; then,
      |          the bootstrap re-label's windows a local day at a time from the newest
      |          (started by the first run after it was queued), pausing before a call
      |          would eat into the cap's reserve for fresh windows, each window keeping
      |          its old label until a new one replaces it; log
      |          records name the run and the call, never their text; a failed call in the
      |          first minutes after a start or wake raises its own failure;
      |          classify_range runs the same over a range past the horizon (no late
      |          windows, no startup gate) for a classification backfill
      +-- past_horizon.py  a classification backfill's plan, writing nothing: its range
      |               on the grid, refused inside the horizon, the windows still to do
      |               from where history begins and their most cost, the cap they count
      |               against, and the failed windows --retry-failed would clear
      +-- spend.py    the spend cap: what runs started this local day and month spent, a
      |               call's estimate from the last week's cost per window (or per token),
      |               the limit a call would cross, whether a full call would cross one
      |               now, and the lower limits a re-label stops at, keeping a day of fresh
      |               windows and a full call in reserve
      +-- readiness.py  what a run can take now past the startup gate, read alike by the
      |               run and status: the settled span (cut at a backfill's end) or why
      |               none has settled (nothing, or all before the horizon), its windows
      |               still to do and those late data has reached
      +-- startup.py  the startup gate: for half an hour at most after the newest start
      |               or wake, wait while records from before it or the wake's own are in
      |               the spool, and until ActivityWatch has answered since
      +-- awake.py    whether the Mac was awake long enough between two instants: asleep
      |               from each slept record until the next record
      +-- windows.py  the settled span on the 5-minute grid (each working ActivityWatch
      |               stream's settled-until, finished spool files waiting, the 14-day
      |               horizon) and its missing streams (stalled streams, a dead capture
      |               agent, records still in the spool; stall clocks count awake time),
      |               the windows still to do, and what each holds: attended, AFK and
      |               unobserved time (captures standing in where there is no AFK
      |               verdict or window focus), apps ranked by attended time, and the
      |               window and recognized text captured outside AFK time
      +-- digest.py   one window as text: its coverage header and apps with titles, URLs
      |               (domain and path) and captured text
      |   +-- text_budget.py  only 8-word runs the window had not shown yet (window text
      |                       first), cut to the window's token budget shared by attended
      |                       time, each cut marked with the tokens it dropped
      +-- prompt.py   one call's request: the rules, the confirmed projects and work types
      |               (each type's line from work_types.py), a hint with the last window's
      |               label, then fenced under a tag new for every call, proposed projects
      |               by handle (#12), descriptions the model wrote, and the digests
      +-- labels.py   the reply's strict schema, and its validation into window labels:
      |               malformed when cut off, not JSON, the wrong shape or naming a window
      |               outside the batch; otherwise a window missing, repeated or breaking
      |               the rules fails alone, and an unknown work type becomes none
      +-- proposals.py  each label's project: none below confidence 0.5, a listed one, or
      |               a "new" name checked against the name rules and resolved on its
      |               match key (through merges, archived ones too), else stored as a
      |               proposed project while the run has made fewer than 3
      +-- client.py   ModelClient (the Protocol): a request (messages, a strict JSON
      |               schema, an output-token cap) -> the reply's text with the tokens
      |               (reasoning ones among them) and cost OpenRouter reported (also
      |               carried by a failed call that reported them), ModelTimeout,
      |               ModelUnreachable and ModelRateLimited among its failures;
      |               OpenRouterClient sends it over HTTPS with the model (the
      |               classifier's unless an eval names another), its reasoning effort,
      |               the routing every call carries and a
      |               120 s deadline on the whole call
      +-- api_key.py  the profile's Keychain entry (dev and stable apart) for the
                      OpenRouter API key, read, stored and checked for (without
                      reading it) through the host adapter; with no key,
                      classification is off; any OpenRouter key stored in an entry
                      a caller names

signals.py   refuse while the signals were projected by an older projection version
run_lock.py  one run at a time: a lock file beside the database, which a second run waits
             up to a minute for and then gives up, and which the OS lets go when a run dies;
             a backfill marks it, and the hourly run skips at once instead of waiting
hourly.py    one hourly run: counted on the failure streak, then the needs-you items notified
streak.py    each run counted on its own failure streak (a file beside the database):
             failed when no model call brought back a reply, ok once one did, neither
             when it made no call or, unless a call answered, when it timed out or could
             not reach OpenRouter in the first minutes after a start or wake; the streak
             notifies after 3 failed runs in a row
frontier.py  for status, from the readiness a run reads: the last run, where settled time
             stops being classified, the windows still to do or why none are, the startup
             gate while it holds runs, the failed windows no run tries again, and
             the bootstrap re-label's days done
bootstrap.py the bootstrap re-label work-types add offers: queued once, at most $2 at once
             and above that only when confirmed, after its estimate (windows, tokens and cost
             from the last week's mean per window sent, days within what the cap leaves it);
             its progress in local days
needs_you.py  the needs-you items, derived from the store: windows past the horizon still
              to do (with the backfill command and its cost) and the monthly cap hit in 2
              of the last 3 months; the hourly run notifies each once, remembered in a file
              beside the database until it clears

timeline.py  one local day's blocks and its unlabelled stretches from the ledger, each
             counted only for its part inside the day
settings.py  the classifier section of the agent's config file: spend cap, horizon and
             text budget, a bad value replaced by its default and reported
audit.py     the call audit: calls past retention pruned (by the command, before it needs
             the key), a call's prompt as its row stores it; one classification window's
             ledger row, deciding run and kept calls; the recent runs with their calls counted

work_types.py  the user's vocabulary: new work types checked (1-3 word names unique on the
               match key, one-line definitions, "not" naming known types, a prompt line of
               at most 300 characters) and stored together; each type's prompt line; the
               last week's blocks, their untyped time and whether that is enough to
               suggest from; the status nudge while none exist, and once too much of the
               week fits none
  +-- suggest.py  work-type suggestions: refused with too little of the week or when the
                  call, priced by its own size, would cross the spend cap; else one call
                  over the week's blocks with no active type, their top apps and domains
                  beside them, made as a suggestion run (no digest version) so it counts
                  against the cap; candidates kept only as add would take them (or as
                  includes an active type gains), naming no project, app, website or known
                  type, long enough over the blocks each was first to name, longest first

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
    store_openrouter_key,
)
from computer_history.classify.audit import (
    CALL_RETENTION,
    RunAudit,
    WindowAudit,
    inspect_window,
    prompt_messages,
    recent_run_audits,
)
from computer_history.classify.bootstrap import (
    ASK_ABOVE_USD,
    BootstrapEstimate,
    BootstrapOffer,
    BootstrapProgress,
    offer_bootstrap,
)
from computer_history.classify.client import (
    CALL_TIMEOUT_SECONDS,
    MODEL,
    OPENROUTER_URL,
    PROVIDER_ROUTING,
    REASONING_EFFORT,
    HttpAnswer,
    Message,
    ModelCallFailed,
    ModelClient,
    ModelRateLimited,
    ModelReply,
    ModelRequest,
    ModelTimeout,
    ModelUnreachable,
    OpenRouterClient,
    ReasoningEffort,
    Role,
    Usage,
    post_json,
)
from computer_history.classify.digest import window_key
from computer_history.classify.frontier import FrontierState, frontier_state
from computer_history.classify.hourly import hourly_run
from computer_history.classify.labels import (
    MIN_CONFIDENCE,
    NEW_PROJECT,
    NO_PROJECT,
    NO_WORK_TYPE,
    InvalidReply,
    ParsedLabel,
    parse_labels,
)
from computer_history.classify.needs_you import (
    NEEDS_YOU_FILE_NAME,
    NeedsYou,
    NeedsYouKind,
    needs_you,
    needs_you_text,
)
from computer_history.classify.past_horizon import (
    PastHorizonPlan,
    failed_to_retry,
    plan_past_horizon,
)
from computer_history.classify.prompt import HANDLE_PREFIX, Hint, build_request, project_choices
from computer_history.classify.proposals import MAX_PROPOSALS_PER_RUN, project_name
from computer_history.classify.readiness import Unsettled
from computer_history.classify.run import (
    MAX_BATCH_GAP,
    ClassifyFailed,
    RunReport,
    classification_batches,
    classify_once,
    classify_range,
)
from computer_history.classify.run_lock import (
    RUN_LOCK_NAME,
    BackfillRunning,
    RunBusy,
    holding_run_lock,
)
from computer_history.classify.settings import (
    DAILY_CAP,
    MONTHLY_CAP,
    ClassifierSettings,
    read_settings,
)
from computer_history.classify.spend import (
    CapLimit,
    Capped,
    Spend,
    SpendCap,
    current_cap,
    spend,
)
from computer_history.classify.startup import GateWait, StartupGate
from computer_history.classify.streak import (
    FAILED_RUNS_BEFORE_ALERT,
    classify_health_file,
)
from computer_history.classify.suggest import (
    LeftOut,
    SuggestionKind,
    Suggestions,
    WorkTypeSuggestion,
    suggest_work_types,
)
from computer_history.classify.text_budget import CHARS_PER_TOKEN, DEFAULT_TEXT_BUDGET
from computer_history.classify.timeline import UNASSIGNED, DayTimeline, TimelineEntry, day_timeline
from computer_history.classify.windows import (
    STALLED_AFTER,
    AppTime,
    CapturedText,
    SourceHealth,
    TextKind,
    WindowActivity,
    captured_text,
    observe_windows,
)
from computer_history.classify.work_types import (
    MAX_PROMPT_LINE_LENGTH,
    NAME_PUNCTUATION,
    SUGGEST_LOOKBACK,
    UNTYPED_SHARE_FOR_NUDGE,
    WorkTypeNudge,
    add_new_work_types,
    work_type_nudge,
)

__all__ = [
    "API_KEY_ACCOUNT",
    "API_KEY_SERVICES",
    "ASK_ABOVE_USD",
    "CALL_RETENTION",
    "CALL_TIMEOUT_SECONDS",
    "CHARS_PER_TOKEN",
    "DAILY_CAP",
    "DEFAULT_TEXT_BUDGET",
    "FAILED_RUNS_BEFORE_ALERT",
    "HANDLE_PREFIX",
    "MAX_BATCH_GAP",
    "MAX_PROMPT_LINE_LENGTH",
    "MAX_PROPOSALS_PER_RUN",
    "MIN_CONFIDENCE",
    "MODEL",
    "MONTHLY_CAP",
    "NAME_PUNCTUATION",
    "NEEDS_YOU_FILE_NAME",
    "NEW_PROJECT",
    "NO_API_KEY",
    "NO_PROJECT",
    "NO_WORK_TYPE",
    "OPENROUTER_URL",
    "PROVIDER_ROUTING",
    "REASONING_EFFORT",
    "RUN_LOCK_NAME",
    "STALLED_AFTER",
    "SUGGEST_LOOKBACK",
    "UNASSIGNED",
    "UNTYPED_SHARE_FOR_NUDGE",
    "ApiKeyNotStored",
    "AppTime",
    "BackfillRunning",
    "BootstrapEstimate",
    "BootstrapOffer",
    "BootstrapProgress",
    "CapLimit",
    "Capped",
    "CapturedText",
    "ClassifierSettings",
    "ClassifyFailed",
    "DayTimeline",
    "FrontierState",
    "GateWait",
    "Hint",
    "HttpAnswer",
    "InvalidReply",
    "LeftOut",
    "Message",
    "ModelCallFailed",
    "ModelClient",
    "ModelRateLimited",
    "ModelReply",
    "ModelRequest",
    "ModelTimeout",
    "ModelUnreachable",
    "NeedsYou",
    "NeedsYouKind",
    "OpenRouterClient",
    "ParsedLabel",
    "PastHorizonPlan",
    "ReasoningEffort",
    "Role",
    "RunAudit",
    "RunBusy",
    "RunReport",
    "SourceHealth",
    "Spend",
    "SpendCap",
    "StartupGate",
    "SuggestionKind",
    "Suggestions",
    "TextKind",
    "TimelineEntry",
    "Unsettled",
    "Usage",
    "WindowActivity",
    "WindowAudit",
    "WorkTypeNudge",
    "WorkTypeSuggestion",
    "add_new_work_types",
    "api_key_set",
    "build_request",
    "captured_text",
    "classification_batches",
    "classify_health_file",
    "classify_once",
    "classify_range",
    "current_cap",
    "day_timeline",
    "failed_to_retry",
    "frontier_state",
    "holding_run_lock",
    "hourly_run",
    "inspect_window",
    "needs_you",
    "needs_you_text",
    "observe_windows",
    "offer_bootstrap",
    "parse_labels",
    "plan_past_horizon",
    "post_json",
    "project_choices",
    "project_name",
    "prompt_messages",
    "read_api_key",
    "read_settings",
    "recent_run_audits",
    "require_api_key",
    "spend",
    "store_api_key",
    "store_openrouter_key",
    "suggest_work_types",
    "window_key",
    "work_type_nudge",
]
