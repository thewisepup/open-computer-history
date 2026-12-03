from __future__ import annotations

import argparse
import json
import shlex
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial

from computer_history.classify import (
    ASK_ABOVE_USD,
    MAX_PROMPT_LINE_LENGTH,
    SUGGEST_LOOKBACK,
    BootstrapEstimate,
    BootstrapOffer,
    LeftOut,
    OpenRouterClient,
    SuggestionKind,
    Suggestions,
    WorkTypeSuggestion,
    add_new_work_types,
    holding_run_lock,
    offer_bootstrap,
    require_api_key,
    suggest_work_types,
)
from computer_history.cli import formatting
from computer_history.cli.classify import classifier_settings
from computer_history.cli.db import opened_store, store_unavailable
from computer_history.host import COMMAND_NAME
from computer_history.store import (
    ActiveWorkType,
    NewWorkType,
    Purpose,
    active_work_types,
    open_store,
)

ADD_HELP = (
    "Add one or several work types, each opened by --type NAME (1-3 words, lowercase) and"
    " followed by its --definition and optional --includes and --not; all are refused if any"
    f" is a duplicate, names an unknown type in --not, or renders a prompt line over"
    f" {MAX_PROMPT_LINE_LENGTH} characters."
)
TYPES_DEST = "types"
LIST_HELP = "List the active work types with their definition, includes and not."
OFFER_LINES = {
    BootstrapOffer.ALREADY_QUEUED: (),
    BootstrapOffer.QUEUED: ("Queued: it starts at the next classification run.",),
    BootstrapOffer.DECLINED: (
        "Not queued: the next work-types add offers it again (--yes queues it without asking).",
    ),
}
SUGGEST_HELP = (
    "Ask the classifier's model once for work types that fit the last"
    f" {SUGGEST_LOOKBACK.days} days of classified blocks (once types exist, only the blocks"
    " none fits), each printed as a work-types add line to paste; stores nothing but the"
    " call's cost, which counts against the spend cap."
)
LEFT_OUT_TEXT = {
    LeftOut.UNDER_AN_HOUR: "under an hour",
    LeftOut.PROJECT: "a project",
    LeftOut.APP: "an app",
    LeftOut.WEBSITE: "a website",
    LeftOut.WORK_TYPE: "an existing or archived work type",
    LeftOut.INVALID: "breaks the work-type rules",
    LeftOut.OVER_LIMIT: "beyond the most shown",
}


@dataclass
class _Draft:
    name: str
    definition: str | None = None
    includes: list[str] = field(default_factory=list[str])
    excludes: list[str] = field(default_factory=list[str])


class _StartType(argparse.Action):
    """Open a new work type."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        drafts: list[_Draft] = getattr(namespace, self.dest) or []
        setattr(namespace, self.dest, [*drafts, _Draft(str(values))])


class _SetDefinition(argparse.Action):
    """Set the definition of the work type the last --type opened."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        draft = _last_draft(parser, namespace, option_string)
        if draft.definition is not None:
            parser.error(f'--definition given twice for "{draft.name}"')
        draft.definition = str(values)


class _ExtendList(argparse.Action):
    """Add comma-separated items to a list of the work type the last --type opened."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        items: list[str] = getattr(_last_draft(parser, namespace, option_string), self.dest)
        items.extend(item.strip() for item in str(values).split(",") if item.strip())


def _last_draft(
    parser: argparse.ArgumentParser, namespace: argparse.Namespace, option_string: str | None
) -> _Draft:
    drafts: list[_Draft] | None = getattr(namespace, TYPES_DEST, None)
    if not drafts:
        parser.error(f"{option_string} must follow the --type it belongs to")
    return drafts[-1]


def add_work_types_commands(work_types: argparse.ArgumentParser) -> None:
    commands = work_types.add_subparsers(dest="work_types_command", required=True)
    add = commands.add_parser("add", help=ADD_HELP, description=ADD_HELP)
    add.add_argument(
        "--type",
        dest=TYPES_DEST,
        action=_StartType,
        required=True,
        metavar="NAME",
        help="starts a work type; repeat for several",
    )
    add.add_argument(
        "--definition", action=_SetDefinition, help="what the type covers, in one line (required)"
    )
    add.add_argument(
        "--includes",
        action=_ExtendList,
        metavar="SYNONYMS",
        help="other words for the type, comma-separated (repeatable)",
    )
    add.add_argument(
        "--not",
        dest="excludes",
        action=_ExtendList,
        metavar="TYPES",
        help="work types this one must not be taken for, existing or added here,"
        " comma-separated (repeatable)",
    )
    add.add_argument(
        "--yes",
        action="store_true",
        help=f"queue the bootstrap re-label without asking, even above ${ASK_ABOVE_USD:.2f}",
    )
    commands.add_parser("list", help=LIST_HELP, description=LIST_HELP)
    suggest = commands.add_parser("suggest", help=SUGGEST_HELP, description=SUGGEST_HELP)
    suggest.add_argument("--json", action="store_true", help="print the suggestions as JSON")
    for sub in (add, commands.choices["list"], suggest):
        sub.add_argument("--db-path", default=argparse.SUPPRESS, help="SQLite database path")


def cmd_work_types(args: argparse.Namespace) -> int:
    return WORK_TYPES_HANDLERS[args.work_types_command](args)


def cmd_add(args: argparse.Namespace) -> int:
    requested = [
        NewWorkType(d.name, d.definition or "", tuple(d.includes), tuple(d.excludes))
        for d in getattr(args, TYPES_DEST)
    ]
    store = open_store(args.database, Purpose.WRITE_EXISTING)
    conn = store.conn
    if conn is None:
        return store_unavailable(store)
    settings = classifier_settings(args.database)
    now = formatting.utc_now()
    with store:
        added = add_new_work_types(conn, requested, now=now)
        names = ", ".join(formatting.printable(w.name) for w in added)
        print(f"Added {len(added)} work {formatting.plural('type', len(added))}: {names}")
        offer = offer_bootstrap(
            conn,
            settings.cap,
            now,
            announce=lambda estimate: print(estimate_line(estimate)),
            confirm=_confirmed,
            yes=args.yes,
        )
    for line in OFFER_LINES[offer]:
        print(line)
    return 0


def estimate_line(estimate: BootstrapEstimate) -> str:
    windows = estimate.windows
    tokens = (
        ""
        if estimate.input_tokens is None or estimate.output_tokens is None
        else f" {estimate.input_tokens:,} input and {estimate.output_tokens:,} output tokens,"
    )
    days = estimate.days_at_cap
    taking = (
        "never at the current spend cap"
        if days is None
        else f"{days} {formatting.plural('day', days)} at the spend cap"
    )
    return (
        f"Bootstrap re-label of all history: {windows:,} {formatting.plural('window', windows)},"
        f"{tokens} about ${estimate.cost_usd:.2f}, {taking}."
    )


def _confirmed() -> bool:
    if not sys.stdin.isatty():
        return False
    try:
        answer = input("Queue it? [y/N] ")
    except (EOFError, KeyboardInterrupt):
        print()
        return False
    return answer.strip().lower() in ("y", "yes")


def cmd_list(args: argparse.Namespace) -> int:
    store = open_store(args.database, Purpose.READ)
    conn = store.conn
    if conn is None:
        return store_unavailable(store)
    with store:
        found = active_work_types(conn)
    for line in list_lines(found):
        print(line)
    return 0


def list_lines(found: list[ActiveWorkType]) -> list[str]:
    if not found:
        return [
            "No work types yet: add some with"
            ' `computer-history work-types add --type NAME --definition "..."`.'
        ]
    lines = [f"Work types ({len(found)} active):"]
    for work_type in found:
        lines.append(f"  {work_type.name}: {formatting.printable(work_type.definition)}")
        if work_type.includes:
            lines.append(f"    includes: {formatting.printable(', '.join(work_type.includes))}")
        if work_type.excludes:
            lines.append(f"    not: {', '.join(work_type.excludes)}")
    return lines


def cmd_suggest(args: argparse.Namespace) -> int:
    settings = classifier_settings(args.database)
    with opened_store(args.database, Purpose.WRITE_EXISTING) as conn:
        found = suggest_work_types(
            conn,
            OpenRouterClient(require_api_key(args.host, args.profile)),
            now=formatting.utc_now(),
            cap=settings.cap,
            run_lock=partial(holding_run_lock, args.database),
        )
    if args.json:
        print(json.dumps(suggestions_json(found), indent=2))
    else:
        for line in suggestion_lines(found):
            print(line)
    return 0


def add_command(work_type: NewWorkType) -> str:
    """The work-types add line that adds the type, quoted for the shell, each value after = so
    one starting with - stays a value."""
    argv = [COMMAND_NAME, "work-types", "add", f"--type={work_type.name}"]
    argv.append(f"--definition={work_type.definition}")
    if work_type.includes:
        argv.append(f"--includes={', '.join(work_type.includes)}")
    if work_type.excludes:
        argv.append(f"--not={', '.join(work_type.excludes)}")
    return shlex.join(argv)


def suggestion_lines(found: Suggestions) -> list[str]:
    read = formatting.duration(found.read.total_seconds())
    blocks = f"{found.blocks} {formatting.plural('block', found.blocks)}"
    days = f"the last {SUGGEST_LOOKBACK.days} days"
    source = (
        f"{read} of {days} that fits no work type ({blocks})"
        if found.untyped_only
        else f"{read} classified in {days} ({blocks})"
    )
    lines = [f"Work-type suggestions from {source}, run {found.run_id}, ${found.usage.cost:.4f}:"]
    if not found.suggestions:
        lines.append("  none: the model offered no candidate that could be kept")
    for suggestion in found.suggestions:
        lines += ["", *_suggestion_lines(suggestion)]
    if found.left_out:
        left = ", ".join(
            f"{count} {LEFT_OUT_TEXT[reason]}" for reason, count in found.left_out.items()
        )
        lines += ["", f"Left out: {left}."]
    lines.append("Nothing is stored until you run an add line.")
    return lines


def _suggestion_lines(suggestion: WorkTypeSuggestion) -> list[str]:
    work_type = suggestion.work_type
    spent = formatting.duration(suggestion.time.total_seconds())
    examples = "; ".join(formatting.printable(e) for e in suggestion.examples)
    shown = [f"    e.g. {examples}"] if examples else []
    if suggestion.kind is SuggestionKind.WIDEN:
        return [
            f'  widen "{work_type.name}" ({spent}): add to its includes',
            f"    {', '.join(work_type.includes)}",
            *shown,
        ]
    return [
        f"  {work_type.name} ({spent}): {work_type.definition}",
        *shown,
        f"    {add_command(work_type)}",
    ]


def suggestions_json(found: Suggestions) -> dict[str, object]:
    return {
        "untyped_only": found.untyped_only,
        "blocks": found.blocks,
        "hours_read": _hours(found.read.total_seconds()),
        "run_id": found.run_id,
        "cost_usd": found.usage.cost,
        "suggestions": [_suggestion_json(s) for s in found.suggestions],
        "left_out": {reason.value: count for reason, count in found.left_out.items()},
    }


def _suggestion_json(suggestion: WorkTypeSuggestion) -> dict[str, object]:
    work_type = suggestion.work_type
    shown: dict[str, object] = {"kind": suggestion.kind.value, "name": work_type.name}
    if suggestion.kind is SuggestionKind.NEW:
        shown |= {
            "definition": work_type.definition,
            "includes": list(work_type.includes),
            "not": list(work_type.excludes),
        }
    else:
        shown["add_includes"] = list(work_type.includes)
    shown |= {
        "hours": _hours(suggestion.time.total_seconds()),
        "examples": list(suggestion.examples),
    }
    if suggestion.kind is SuggestionKind.NEW:
        shown["command"] = add_command(work_type)
    return shown


def _hours(seconds: float) -> float:
    return round(seconds / 3600, 2)


WORK_TYPES_HANDLERS: dict[str, Callable[[argparse.Namespace], int]] = {
    "add": cmd_add,
    "list": cmd_list,
    "suggest": cmd_suggest,
}
