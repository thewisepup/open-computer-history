from __future__ import annotations

import argparse
import json
from datetime import date, datetime

from computer_history.classify import DayTimeline, TimelineEntry, day_timeline
from computer_history.cli import formatting
from computer_history.cli.db import store_unavailable
from computer_history.store import Purpose, WindowOutcome, open_store, utc_iso

UNASSIGNED = "Unassigned"
STRETCH_NAMES = {
    WindowOutcome.AFK: "AFK",
    WindowOutcome.EMPTY: "nothing in front",
    WindowOutcome.UNOBSERVED: "unobserved",
    WindowOutcome.FAILED: "not labelled (the reply failed validation)",
    WindowOutcome.CAPPED: "not labelled (spend cap)",
}


def timeline_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--date",
        type=date_arg,
        help="the local day to show, as YYYY-MM-DD (default: today)",
    )
    sub.add_argument(
        "--json", action="store_true", help="print the day as one JSON object (UTC ISO times)"
    )


def date_arg(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not a YYYY-MM-DD date: {value!r}") from exc


def cmd_timeline(args: argparse.Namespace) -> int:
    store = open_store(args.database, Purpose.READ)
    conn = store.conn
    if conn is None:
        return store_unavailable(store)
    day = args.date or formatting.utc_now().astimezone().date()
    with store:
        timeline = day_timeline(conn, day)
    if args.json:
        print(json.dumps(timeline_document(timeline), indent=2))
    else:
        for line in timeline_lines(timeline):
            print(line)
    return 0


def timeline_lines(timeline: DayTimeline) -> list[str]:
    lines = [f"Timeline for {timeline.day.isoformat()} (local time):"]
    if not timeline.entries:
        return [*lines, "  nothing classified on this day yet"]
    lines += [_entry_line(entry, timeline) for entry in timeline.entries]
    totals = timeline.totals
    shown = ", ".join(
        f"{_outcome_name(outcome)} {formatting.duration(totals[outcome])}"
        for outcome in WindowOutcome
        if totals[outcome]
    )
    return [*lines, f"Total: {shown}"]


def _entry_line(entry: TimelineEntry, timeline: DayTimeline) -> str:
    first, last = max(entry.started_at, timeline.start), min(entry.ended_at, timeline.end)
    line = f"  {_clock(first)}-{_clock(last)}  {formatting.duration(entry.seconds_in_day):>7}  "
    if entry.outcome is WindowOutcome.LABELLED:
        labels = formatting.printable(entry.project or UNASSIGNED)
        if entry.work_type:
            labels += f" · {formatting.printable(entry.work_type)}"
        line += labels
        if entry.summary:
            line += f": {formatting.printable(entry.summary)}"
    else:
        line += STRETCH_NAMES[entry.outcome]
    if entry.started_at < timeline.start:
        line += f" (from {formatting.when(entry.started_at)})"
    if entry.ended_at > timeline.end:
        line += f" (until {formatting.when(entry.ended_at)})"
    return line


def _clock(at: datetime) -> str:
    return at.astimezone().strftime("%H:%M")


def _outcome_name(outcome: WindowOutcome) -> str:
    return "labelled" if outcome is WindowOutcome.LABELLED else STRETCH_NAMES[outcome]


def timeline_document(timeline: DayTimeline) -> dict[str, object]:
    """The day as JSON: its bounds, each entry with its full time range and its seconds inside
    the day, and the day's totals."""
    return {
        "day": timeline.day.isoformat(),
        "start": utc_iso(timeline.start),
        "end": utc_iso(timeline.end),
        "entries": [
            {
                "outcome": entry.outcome.value,
                "started_at": utc_iso(entry.started_at),
                "ended_at": utc_iso(entry.ended_at),
                "seconds_in_day": round(entry.seconds_in_day),
                "project": entry.project,
                "work_type": entry.work_type,
                "summary": entry.summary,
                "tags": list(entry.tags),
            }
            for entry in timeline.entries
        ],
        "seconds": {outcome.value: seconds for outcome, seconds in timeline.totals.items()},
    }
