from __future__ import annotations

import argparse
import json
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from socket import gethostname

from computer_history.classify import (
    NO_API_KEY,
    SUGGEST_LOOKBACK,
    UNTYPED_SHARE_FOR_NUDGE,
    BootstrapProgress,
    FrontierState,
    GateWait,
    StartupGate,
    Unsettled,
    WorkTypeNudge,
    needs_you_text,
)
from computer_history.cli import formatting
from computer_history.cli.db import outdated_note, store_unavailable
from computer_history.cli.formatting import (
    ago,
    app_name,
    before_now,
    db_size,
    duration,
    finding_lines,
    human_size,
    local_midnight,
    plural,
    printable,
    when,
)
from computer_history.cli.sources import AW_CHECK_TIMEOUT_SECONDS
from computer_history.cli.status_json import status_document
from computer_history.sources import (
    ActivityWatch,
    AWClient,
    CaptureHealth,
    ProjectionState,
    StreakHealth,
    ingest_health_file,
    resolve_spool_path,
)
from computer_history.sources.capture_spool import (
    CAPTURE_TOLERANCE,
    SCREENSHOT_SOURCE,
    UNREADABLE_FOLDER,
    WINDOW_TEXT_SOURCE,
    ScreenshotHealth,
    ScreenshotTally,
)
from computer_history.stable import (
    DAILY_BACKUP,
    DAILY_FOLDER_NAME,
    DAILY_KEPT,
    AgentStatus,
    BackupInventory,
    UpdateAction,
    UpdateLogEntry,
    stable_layout,
    version_name,
)
from computer_history.status import (
    ApiKeyState,
    CaptureGaps,
    ClassificationDetails,
    InstallDetails,
    JudgedElsewhere,
    SavedWatchdog,
    StatusReport,
    StoreDetails,
    status_report,
)
from computer_history.store import (
    MIN_GAP_SECONDS,
    STATUS_WINDOW,
    Gap,
    OpenedStore,
    Profile,
    Purpose,
    SourceSummary,
    StoreState,
    default_db_path,
    open_store,
)
from computer_history.store.classification import MAX_WINDOW_ATTEMPTS
from computer_history.watchdog import REOPEN_LIMIT, Finding, Reason, WatchdogFile

MAX_GAPS_SHOWN = 10
LIVE_CHECKS_TITLE = "Watchdog checks (run now, nothing notified):"
MAX_APP_PAIRS_SHOWN = 3
HELD_FOR = {GateWait.SPOOL: "the spool to drain", GateWait.ACTIVITYWATCH: "ActivityWatch to answer"}


def cmd_status(args: argparse.Namespace) -> int:
    """Print the given database's sections, then the stable install's."""
    db_path: Path = args.database
    spool_path = resolve_spool_path(args.spool_path, db_path, args.profile)
    now = formatting.utc_now()
    client = AWClient(args.aw_url, timeout=AW_CHECK_TIMEOUT_SECONDS)
    with open_store(db_path, Purpose.READ) as store:
        report = status_report(
            store,
            client,
            args.host,
            layout=stable_layout(),
            stable_watchdog=WatchdogFile.beside(default_db_path(Profile.STABLE)),
            spool=spool_path,
            profile=args.profile,
            now=now,
            hostname=gethostname(),
            day_start=local_midnight(now),
        )
    if args.json:
        document = status_document(
            store, report, aw_url=args.aw_url, spool=spool_path, profile=args.profile, now=now
        )
        print(json.dumps(document, indent=2, ensure_ascii=False))
        return _exit_code(store, report.store)
    code = _print_store(store, report, args.aw_url, spool_path, now)
    print()
    _print_classification(report.classification, now)
    print()
    _print_backups(report.backups, report.backups_overdue, now)
    print()
    _print_install(report.install, args.profile, now)
    print()
    _print_launch_agents(report.agents, report.agents_error)
    print()
    _print_watchdog(report.watchdog, now)
    return code


def _print_store(
    store: OpenedStore, report: StatusReport, aw_url: str, spool_path: Path, now: datetime
) -> int:
    db_path = store.path
    assessment = report.assessment
    ingest_banner, ingest_line = _ingest(assessment.health, assessment.health_error, db_path, now)
    aw_banner, aw_line = _activitywatch(assessment.activitywatch, assessment.aw_sources, aw_url)
    banners = [banner for banner in (ingest_banner, aw_banner) if banner is not None]
    if banners:
        print("\n".join(banners))
        print()
    if store.state is StoreState.MISSING:
        print(f"Database:      {db_path} (not created yet; run `computer-history ingest`)")
    elif store.state not in (StoreState.BUSY, StoreState.UNREADABLE):
        print(f"Database:      {db_path} ({db_size(db_path)}, schema v{store.version})")
    print(aw_line)
    print(ingest_line)
    if store.state is StoreState.OUTDATED:
        print(f"  note: {outdated_note(store)}. No store details until then.")
    if report.store is not None and not report.store.projection.current:
        print(f"  note: {_projection_note(report.store.projection)}")
    print()
    print(LIVE_CHECKS_TITLE)
    for line in finding_lines(assessment.findings, now):
        print(line)
    details = report.store
    if details is not None:
        print()
        _print_sources(details.sources, now)
        print()
        _print_gaps(details)
        print()
        _print_agent(details.capture, spool_path, now)
        print()
        _print_screenshots(details.screenshots, now)
        print()
        _print_counts(details.counts)
    return _exit_code(store, details)


def _projection_note(projection: ProjectionState) -> str:
    return (
        f"signals were projected with projection v{projection.stored}, before this code's"
        f" v{projection.code}, and may still hold secrets; run `computer-history rebuild-signals`"
    )


def _exit_code(store: OpenedStore, details: StoreDetails | None) -> int:
    """0 unless the database exists but cannot be read, when it prints why and returns 1."""
    if details is not None or store.state in (StoreState.MISSING, StoreState.OUTDATED):
        return 0
    return store_unavailable(store)


def _activitywatch(
    found: Finding, streams: tuple[str, ...] | None, aw_url: str
) -> tuple[str | None, str]:
    if found.reason is Reason.UNREACHABLE:
        banner = f"!! ActivityWatch is UNREACHABLE at {aw_url}: nothing new can be ingested."
        return banner, f"ActivityWatch: {aw_url}"
    names = ", ".join(streams or []) or "none of window/AFK/web"
    return None, f"ActivityWatch: {aw_url} (sources: {names})"


def _print_classification(details: ClassificationDetails, now: datetime) -> None:
    print("Classification:")
    match details.api_key:
        case ApiKeyState.UNREADABLE:
            print(f"  api key       cannot be read: {details.api_key_error}")
        case ApiKeyState.SET:
            print(f'  api key       set (Keychain entry "{details.keychain_service}")')
        case ApiKeyState.UNSET:
            print(f"  off: {NO_API_KEY}")
    if details.frontier is not None:
        for line in _frontier_lines(details.frontier, now):
            print(f"  {line}")
    for item in details.needs_you or ():
        print(f"  Needs you     {needs_you_text(item)}")
    if details.streak_error is not None:
        print(f"  failing       cannot read the failure streak: {details.streak_error}")
    elif details.streak is not None and details.streak.consecutive_failures:
        streak = details.streak
        runs = streak.consecutive_failures
        print(
            f"  FAILING       {runs:,} {plural('run', runs)} in a row since"
            f" {when(streak.failing_since)}: {printable(streak.last_error or '')}"
        )
    if details.work_types is not None:
        print(f"  work types    {_work_types(details.work_types, details.nudge)}")
    cap, spent = details.cap, details.spend
    if spent is not None:
        print(
            f"  spend         ${spent.today_usd:.2f} today of ${cap.daily_usd:.2f},"
            f" ${spent.month_usd:.2f} this month of ${cap.monthly_usd:.2f}"
        )
    capped = details.capped
    if capped is not None:
        left = duration((capped.until - now).total_seconds())
        print(
            f"  capped until  {when(capped.until)} (in {left}):"
            f" the {capped.limit.value} spend cap is reached"
        )
    for problem in details.config_problems:
        print(f"  config problem: {problem}")


def _frontier_lines(frontier: FrontierState, now: datetime) -> list[str]:
    run = frontier.last_run
    if run is None:
        lines = ["last run      never"]
    else:
        windows = sum(run.totals.windows.values())
        outcome = f"{run.status.value} ({run.error})" if run.error else run.status.value
        lines = [
            f"last run      {ago(run.started_at, now)}: {outcome}, {windows}"
            f" {plural('window', windows)}, ${run.totals.cost:.4f}"
        ]
    lines.append(f"classified    {_classified(frontier)}")
    if frontier.held is not None:
        lines.append(f"held          {_held(frontier.held)}")
    failed = frontier.failed
    if failed is not None:
        lines.append(
            f"failed        {failed.count:,} {plural('window', failed.count)} failed after"
            f" {MAX_WINDOW_ATTEMPTS} attempts (oldest {when(failed.oldest)}), see"
            " `computer-history classify inspect --window <time>`"
        )
    bootstrap = frontier.bootstrap
    if bootstrap is not None:
        lines.append(f"bootstrap     {_bootstrap(bootstrap)}")
    return lines


def _bootstrap(progress: BootstrapProgress) -> str:
    if progress.days_done is None or progress.days_total is None:
        where = "re-label queued, starts at the next run"
    else:
        where = f"{progress.days_done} of {progress.days_total} days done"
    if progress.starved:
        return f"{where}; paused: the spend cap leaves nothing past the fresh-window reserve"
    return where


def _held(gate: StartupGate) -> str:
    waits = " and ".join(HELD_FOR[wait] for wait in GateWait if wait in gate.waits)
    by = "" if gate.ends_by is None else f" before {when(gate.ends_by)} at the latest"
    return f"after a start or wake, no model call{by}: waiting for {waits}"


def _classified(frontier: FrontierState) -> str:
    match frontier.unsettled:
        case Unsettled.NOTHING:
            return "nothing yet: ActivityWatch has settled no whole window"
        case Unsettled.BEFORE_HORIZON:
            return "nothing to do: all settled time is older than the classification horizon"
        case None:
            pass
    backlog = frontier.backlog or 0
    left = f"{formatting.windows(backlog)} still to do" if backlog else "nothing left to do"
    if frontier.classified_until is None:
        return f"nothing yet, {left}"
    return f"up to {when(frontier.classified_until)}, {left}"


def _work_types(active: int, nudge: WorkTypeNudge | None) -> str:
    match nudge:
        case WorkTypeNudge.NONE_YET:
            return "none yet, suggestions after a few hours of activity"
        case WorkTypeNudge.SUGGEST:
            return (
                "none yet. Run `computer-history work-types suggest` to get candidates from"
                " your activity."
            )
        case WorkTypeNudge.UNTYPED:
            return (
                f"{active} active, but over {UNTYPED_SHARE_FOR_NUDGE:.0%} of the last"
                f" {SUGGEST_LOOKBACK.days} days fits none. Run `computer-history work-types"
                " suggest` for new types or wider ones."
            )
        case None:
            return f"{active} active (`computer-history work-types list`)"


def _print_install(install: InstallDetails, profile: Profile, now: datetime) -> None:
    print("Stable install:")
    print(f"  this run      {profile.value}")
    for name, version in (("current", install.current), ("previous", install.previous)):
        if version is None:
            print(f"  {name:<13} none")
        else:
            print(f"  {name:<13} {version.name}, installed {ago(version.installed_at, now)}")
    agent = install.agent
    if agent is None:
        unreadable = f" ({install.agent_record_error})" if install.agent_record_error else ""
        print(f"  agent         built from unknown{unreadable}")
    else:
        built = version_name(agent.built_from)
        print(f"  agent         built from {built}, installed {ago(agent.installed_at, now)}")
    if install.agent_fallback is not None:
        print(f"                {_update_entry(install.agent_fallback, now, fell_back=True)}")
    print(f"  last update   {_last_update(install, now)}")


def _last_update(install: InstallDetails, now: datetime) -> str:
    if install.update_log_error is not None:
        return f"unreadable update log: {install.update_log_error}"
    entry = install.last_update
    if entry is None:
        return "none yet"
    return _update_entry(entry, now, fell_back=entry.action is UpdateAction.FELL_BACK)


def _update_entry(entry: UpdateLogEntry, now: datetime, *, fell_back: bool) -> str:
    shown = "fell back" if fell_back else entry.action.value
    line = f"{shown} {entry.from_version} -> {entry.to_version}, {ago(entry.at, now)}"
    return f"{line}: {entry.reason}" if fell_back else line


def _print_launch_agents(statuses: list[AgentStatus] | None, error: str | None) -> None:
    print("Stable install's LaunchAgents:")
    if statuses is None:
        print(f"  cannot ask launchd: {error}")
        return
    width = max(len(status.name) for status in statuses)
    for status in statuses:
        print(f"  {status.name:<{width}}  {_job(status)}  {status.label}")


def _job(status: AgentStatus) -> str:
    state = status.state
    if state is None or not state.loaded:
        return "installed, not loaded" if status.installed else "not installed"
    return "loaded, not running" if state.pid is None else f"loaded, running (pid {state.pid})"


def _print_backups(kept: BackupInventory, overdue: bool, now: datetime) -> None:
    print("Backups:")
    if not kept.daily and not kept.pre_update:
        daily = kept.folder / DAILY_FOLDER_NAME
        print(f"  none yet (the daily backup takes one a day into {daily})")
        return
    if kept.daily:
        latest = kept.daily[-1]
        print(
            f"  latest        {latest.day}, taken {ago(latest.taken_at, now)},"
            f" {human_size(latest.size)}"
        )
        print(
            f"  daily         {len(kept.daily)} kept (the newest {DAILY_KEPT}), oldest"
            f" {kept.daily[0].day}"
        )
    else:
        print("  daily         none yet")
    if kept.pre_update:
        print(
            f"  pre-update    {len(kept.pre_update)} kept, newest taken"
            f" {when(kept.pre_update[-1].taken_at)}"
        )
    print("  integrity     each passed SQLite's integrity check before it was kept")
    print(f"  folder        {kept.folder}")
    if overdue:
        missing = f"since {kept.daily[-1].day}" if kept.daily else "taken yet"
        print(
            f"  warning: no daily backup {missing}; check that {DAILY_BACKUP.label} is loaded"
            " and read its log"
        )


def _print_watchdog(saved: SavedWatchdog, now: datetime) -> None:
    print("Stable watchdog:")
    if saved.error is not None:
        print(f"  last run       unreadable state: {saved.error}")
        return
    state = saved.state
    if state.ran_at is None:
        print(f"  last run       none yet (no state at {saved.path})")
        return
    print(f"  last run       {ago(state.ran_at, now)}")
    for line in finding_lines(state.findings, now, state.notified):
        print(line)
    reopens = saved.reopens
    if reopens:
        print(
            f"  reopened       ActivityWatch {len(reopens)} {plural('time', len(reopens))}"
            f" in the last hour (at most {REOPEN_LIMIT})"
        )
    for error in state.errors:
        print(f"  error: {error}")
    if saved.stopped:
        print(
            f"  warning: the watchdog last ran {duration((now - state.ran_at).total_seconds())}"
            " ago; it runs every minute while its LaunchAgent is loaded"
        )


def _ingest(
    health: StreakHealth | None, error: str | None, db_path: Path, now: datetime
) -> tuple[str | None, str]:
    if error is not None:
        return None, f"Ingest:        cannot read {ingest_health_file(db_path).path}: {error}"
    if health is None:
        return None, "Ingest:        no `ingest --watch` has reported yet"
    line = f"Ingest:        {_ingest_state(health)}, last cycle {ago(health.cycle_at, now)}"
    if not health.consecutive_failures:
        return None, line
    last = "never" if health.last_success_at is None else ago(health.last_success_at, now)
    banner = f"!! ingest is {_ingest_state(health)}: {printable(health.last_error or '')}"
    return banner, f"{line}\n  last success  {last}"


def _ingest_state(health: StreakHealth) -> str:
    if not health.consecutive_failures or health.failing_since is None:
        return "ok"
    return f"FAILING since {when(health.failing_since)} ({health.consecutive_failures:,} cycles)"


def _print_sources(summaries: list[SourceSummary], now: datetime) -> None:
    print("Sources:")
    if not summaries:
        print("  none yet (run `computer-history ingest`)")
        return
    width = max(len(s.source) for s in summaries)
    for s in summaries:
        print(
            f"  {s.source:<{width}}  {s.observation_count:>8,} observations"
            f"  latest end {when(s.latest_ended_at)}"
            f"  settled until {when(s.settled_until)} ({_freshness(s, now)})"
        )
    if any(s.source in ActivityWatch.projectors for s in summaries):
        print(
            "  (an ActivityWatch source is settled only up to the start of its current,"
            " still-growing window/tab/AFK event, so lag includes that event's length)"
        )


def _freshness(summary: SourceSummary, now: datetime) -> str:
    if summary.advanced_at is None:
        return "never ingested"
    if summary.settled_until is None:
        return f"progress moved {duration((now - summary.advanced_at).total_seconds())} ago"
    return before_now(now - summary.settled_until, " behind now")


def _print_gaps(details: StoreDetails) -> None:
    print(
        f"Coverage gaps (unobserved: nothing recorded) of {duration(MIN_GAP_SECONDS)} or"
        f" more, in the {STATUS_WINDOW.total_seconds() / 3600:g}h up to each source's"
        " settled-until time (or its latest observation, if it has none):"
    )
    if not details.sources:
        print("  nothing to check yet")
    for checked in details.gaps:
        if isinstance(checked, CaptureGaps):
            _print_capture_gaps(checked)
            continue
        if isinstance(checked, JudgedElsewhere):
            print(f"  {checked.source}: not checked (coverage is judged from {checked.by} records)")
            continue
        source = checked.summary.source
        if checked.span is None:
            print(f"  {source}: no observations yet")
            continue
        if not checked.checkable:
            print(f"  {source}: no settled span to check yet")
            continue
        _print_gap_list(source, checked.span[0], [(gap, "") for gap in checked.gaps])


def _print_capture_gaps(checked: CaptureGaps) -> None:
    coverage = checked.coverage
    if coverage is None:
        print(f"  {WINDOW_TEXT_SOURCE}: no settled span to check yet")
        return
    print(
        f"  {WINDOW_TEXT_SOURCE} from {when(coverage.start)} to {when(coverage.end)} (unobserved:"
        f" aw-afk shows you active, no record within {duration(CAPTURE_TOLERANCE.total_seconds())},"
        " not paused or asleep):"
    )
    gaps = [(gap, f", {cause.value}") for gap, cause in checked.gaps]
    _print_gap_list(WINDOW_TEXT_SOURCE, coverage.start, gaps)


def _print_gap_list(source: str, start: datetime, gaps: Sequence[tuple[Gap, str]]) -> None:
    """Each gap up to the first few, with what follows it on its line, then how many more."""
    if not gaps:
        print(f"  {source}: no gaps since {when(start)}")
    for gap, cause in gaps[:MAX_GAPS_SHOWN]:
        print(
            f"  warning: no {source} coverage from {when(gap.start)} to {when(gap.end)}"
            f" ({duration(gap.seconds)}){cause}"
        )
    if len(gaps) > MAX_GAPS_SHOWN:
        print(f"  warning: ... and {len(gaps) - MAX_GAPS_SHOWN} more {source} gaps")


def _print_agent(health: CaptureHealth, spool_path: Path, now: datetime) -> None:
    if not health.reported:
        print(f"Capture agent: has not reported yet (no {WINDOW_TEXT_SOURCE} records stored)")
        print(f"  spool         {_spool(health, spool_path, now)}")
        return
    print("Capture agent:")
    print(f"  last capture  {ago(health.last_capture, now)}")
    print(f"  spool         {_spool(health, spool_path, now)}")
    t = health.today
    print(
        f"  today         {t.captures:,} captures stored, {t.excluded:,} excluded,"
        f" {t.cut_off:,} cut off, {t.timed_out:,} timed out, {t.slept:,} slept, {t.woke:,} woke"
    )
    paused = "no" if health.paused_since is None else f"yes, since {ago(health.paused_since, now)}"
    print(f"  paused        {paused}")
    _print_agreement(health)


def _print_agreement(health: CaptureHealth) -> None:
    agreement = health.agreement
    if agreement is None:
        print("  app agreement no captures to check yet")
        return
    judged = agreement.matched + agreement.differ
    if judged == 0:
        if not agreement.unjudged:
            print("  app agreement no captures to check")
        elif agreement.spans:
            print("  app agreement cannot be judged: no aw-window data near any capture")
        else:
            print("  app agreement cannot be judged: no aw-window data from this machine")
        return
    print(
        f"  app agreement {agreement.matched:,} of {judged:,} captures match aw-window"
        f" ({agreement.differ:,} differ, {agreement.unjudged:,} without aw-window data)"
    )
    for captured, seen, n in agreement.pairs[:MAX_APP_PAIRS_SHOWN]:
        print(f"                {n:,} x {app_name(captured)} -> {app_name(seen)}")


def _spool(health: CaptureHealth, spool_path: Path, now: datetime) -> str:
    spool = health.spool
    if spool is None:
        return f"cannot be inspected: {health.spool_error}"
    waiting = f"{spool.waiting:,} finished {plural('file', spool.waiting)} waiting"
    if spool.oldest_finished_at is not None:
        waiting += f" (oldest {before_now(now - spool.oldest_finished_at)})"
    return f"{waiting}, {spool.unreadable:,} in {UNREADABLE_FOLDER}/  ({spool_path})"


def _print_screenshots(shots: ScreenshotHealth, now: datetime) -> None:
    if not shots.reported:
        print(f"Screenshots: none stored yet (no {SCREENSHOT_SOURCE} records)")
        return
    print("Screenshots:")
    kept = shots.last_kept
    if kept is None:
        print("  last kept     none yet")
    else:
        path = "(no path)" if kept.image_path is None else printable(kept.image_path)
        print(f"  last kept     {ago(kept.at, now)}, {app_name(kept.app)}, {path}")
    print(f"  today         {_statuses(shots.today)}")
    print(f"  all stored    {_statuses(shots.total)}")
    print(
        f"  disk          {human_size(shots.total.image_bytes)} in total,"
        f" {human_size(shots.today.image_bytes)} today (from kept records)"
    )
    missing = shots.no_permission
    if missing is None:
        return
    if missing.current:
        print(
            "  warning: Screen Recording permission is missing since"
            f" {ago(missing.since, now)} (records say no-permission, and no"
            " screenshot was taken since). Grant it in System Settings > Privacy & Security"
            " > Screen Recording."
        )
    else:
        print(
            f"  permission    last recorded missing {ago(missing.last, now)}, missing since"
            f" {ago(missing.since, now)}; no screenshot record since says whether it is held"
        )


def _statuses(tally: ScreenshotTally) -> str:
    return ", ".join(f"{n:,} {status}" for status, n in tally.statuses.items())


def _print_counts(counts: dict[str, int]) -> None:
    print("Rows:")
    ordered = sorted(counts, key=lambda name: (name not in ("observations", "signals"), name))
    width = max((len(name) for name in ordered), default=0)
    for name in ordered:
        print(f"  {name:<{width}}  {counts[name]:>10,}")
