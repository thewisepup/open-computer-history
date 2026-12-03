from __future__ import annotations

import json
from collections.abc import Mapping
from html import escape

from computer_history.classify import DEFAULT_TEXT_BUDGET
from computer_history.classify.digest import digest
from computer_history.model_eval.review import (
    MAX_MISSED_PLANTS,
    MAX_RESHOW_DISAGREEMENT,
    AuditMark,
    Field,
    Queue,
    ReviewReport,
    ReviewSession,
    field_values,
    review_report,
    run_of_alike,
)
from computer_history.review_page.keymap import KEYMAP, keymap_document

NONE = "none"
STYLE = """
:root { color-scheme: light dark; --accent: #2f6feb; --ok: #2da44e; --warn: #d1242f; }
body { font: 15px/1.45 -apple-system, system-ui, sans-serif; margin: 0 auto; max-width: 980px;
  padding: 16px; }
a { color: var(--accent); }
header { display: flex; gap: 12px; flex-wrap: wrap; align-items: baseline; }
.field { padding: 6px 8px; border: 2px solid transparent; border-radius: 6px; margin: 4px 0; }
.field.focus { border-color: var(--accent); }
.value { font-weight: 600; }
.choices button, nav button, .marks button, .pick { margin: 2px; cursor: pointer; }
button.on { outline: 2px solid var(--accent); }
.unsure { color: var(--warn); font-weight: 600; }
.warn { color: var(--warn); }
pre { white-space: pre-wrap; background: color-mix(in srgb, CanvasText 6%, Canvas);
  padding: 10px; border-radius: 6px; overflow-x: auto; }
table { border-collapse: collapse; width: 100%; }
td, th { border: 1px solid color-mix(in srgb, CanvasText 20%, Canvas); padding: 4px 6px;
  vertical-align: top; text-align: left; }
#progress { position: fixed; inset: 10% 10% auto 10%; background: Canvas; padding: 16px;
  border: 2px solid var(--accent); border-radius: 8px; }
#flash { position: fixed; top: 8px; right: 8px; padding: 4px 10px; border-radius: 6px; }
#flash.ok { background: var(--ok); color: white; }
#flash.refused { background: var(--warn); color: white; }
dialog input { width: 30em; max-width: 80vw; }
"""


def index_page(sessions: Mapping[Queue, ReviewSession], missing: Mapping[Queue, str]) -> str:
    """The queue list, each with its progress and report, and the keymap."""
    parts = ["<h1>Model eval review</h1>"]
    for queue in Queue:
        parts.append(f"<h2>{escape(queue.value.capitalize())}</h2>")
        if queue in sessions:
            parts.append(f'<p><a href="/{queue.value}">Open the {queue.value} queue</a></p>')
            parts.append(report_html(review_report(sessions[queue]), sessions[queue]))
        else:
            parts.append(f"<p>{escape(missing.get(queue, 'not available'))}</p>")
    parts.append("<h2>Keys</h2><table>")
    for binding in KEYMAP:
        shift = "Shift+" if binding.shift else ""
        key = "Space" if binding.key == " " else binding.key
        parts.append(f"<tr><td>{escape(shift + key)}</td><td>{escape(binding.help)}</td></tr>")
    parts.append("</table>")
    return _document("Model eval review", "", "".join(parts))


def queue_page(session: ReviewSession) -> str:
    """The queue's page: the current window, with the keymap and script that drive it."""
    keymap = _script_json(keymap_document())
    body = (
        f'<main id="item">{item_fragment(session)}</main>'
        '<div id="flash" hidden></div>'
        '<dialog id="ask"><form method="dialog"><label id="ask-label"></label><br>'
        '<input id="ask-input" list="ask-list" autocomplete="off"><datalist id="ask-list">'
        "</datalist></form></dialog>"
        f'<script id="keymap" type="application/json">{keymap}</script>'
        '<script src="/review.js"></script>'
    )
    return _document(f"Eval review: {session.queue.value}", session.queue.value, body)


def item_fragment(session: ReviewSession) -> str:
    """The current window with its fields, marks or finalists' answers, the buttons for the
    mouse, and the progress panel shown while Tab is held."""
    report = review_report(session)
    progress = report.progress
    index = session.current()
    panel = f'<div id="progress" hidden>{report_html(report, session)}</div>'
    if index is None:
        return (
            f"<h2>All {progress.total} windows in the {session.queue.value} queue are done</h2>"
            f"{report_html(report, session)}"
            f'<nav><button data-go="{session.position - 1}">Back one window</button>'
            '<button data-command="undo">Undo</button>'
            '<button data-command="go-to">Go to window…</button>'
            '<button data-command="pause">Switch queue</button></nav>'
        )
    answer = session.draft(index)
    window = session.window(index)
    run = len(run_of_alike(session))
    window_set = session.sets[session.items[index].set]
    header = [
        f"<strong>{escape(session.queue.value)}</strong>",
        f"window {session.position + 1} of {progress.total}",
        f'<span id="done">{progress.done} done</span>',
    ]
    if session.queue is Queue.AUDIT:
        header.append(f"domain: {escape(window_set.domain)}")
    if run > 1:
        header.append(f"run of {run} alike (Shift+Space accepts all)")
    if answer.unsure:
        header.append('<span class="unsure">unsure</span>')
    parts = [f"<header>{' · '.join(header)}</header>"]
    if session.queue is Queue.COMPARE:
        parts.append(_compare(session, index))
    else:
        parts += [_field(session, index, field) for field in Field]
    if session.queue is Queue.AUDIT:
        parts.append(_marks(answer.mark))
        if window.note:
            parts.append(f"<p>Written to be hard because: {escape(window.note)}</p>")
    if answer.note:
        parts.append(f"<p>Note: {escape(answer.note)}</p>")
    start = window.activity.start.astimezone()
    parts.append(
        f"<p>{escape(start.strftime('%a %d %b %H:%M'))}</p>"
        f"<pre>{escape(digest(window.activity, window.captures, DEFAULT_TEXT_BUDGET))}</pre>"
    )
    parts.append(
        "<nav>"
        f'<button data-go="{session.position - 1}">← Back</button>'
        '<button data-command="accept">Accept (Space)</button>'
        '<button data-command="accept-run">Accept run (Shift+Space)</button>'
        '<button data-command="undo">Undo (R)</button>'
        '<button data-command="unsure">Unsure (F)</button>'
        '<button data-command="note">Note (T)</button>'
        '<button data-command="search">Project search (E)</button>'
        f'<button data-go="{session.position + 1}">Skip →</button>'
        '<button data-command="go-to">Go to window…</button>'
        '<button data-command="pause">Switch queue (Esc)</button>'
        "</nav>"
    )
    projects = _script_json(session.projects(session.items[index].set))
    parts.append(f'<script id="projects" type="application/json">{projects}</script>')
    return "".join(parts) + panel


def report_html(report: ReviewReport, session: ReviewSession) -> str:
    """Progress with the time left, each sitting's planted checks, re-shown agreement, and the
    tally of audit marks or finalist picks."""
    progress = report.progress
    lines = [f"{progress.done} of {progress.total} windows done, {progress.unsure} unsure"]
    left = progress.seconds_left()
    if left is not None and progress.seconds_per_window is not None:
        lines.append(
            f"about {round(left / 60)} min left at {progress.seconds_per_window:.0f} s a window"
        )
    for sitting in report.planted:
        if not sitting.planted:
            continue
        line = (
            f"Sitting {escape(sitting.sitting)}: caught {sitting.caught} of {sitting.planted}"
            " planted wrong labels"
        )
        if sitting.recheck():
            line += (
                f' <span class="warn">missed more than {MAX_MISSED_PLANTS}: re-check windows'
                f" {sitting.first}–{sitting.last} (Go to window…)</span>"
            )
        lines.append(line)
    reshows = report.reshows
    if reshows.labelled:
        line = f"Re-shown windows: {reshows.labelled} labelled again, {reshows.disagreed} disagreed"
        if reshows.fuzzy():
            line += (
                f' <span class="warn">over {MAX_RESHOW_DISAGREEMENT:.0%}: the project or'
                " work-type definitions are fuzzy</span>"
            )
        lines.append(line)
    if session.queue is Queue.AUDIT:
        lines.append(", ".join(f"{m.value}: {report.marks.get(m, 0)}" for m in AuditMark))
    if session.queue is Queue.COMPARE:
        picks = ", ".join(f"{escape(m)}: {n}" for m, n in sorted(report.picks.items()))
        lines.append(f"Picks: {picks or 'none yet'}")
    return "<ul>" + "".join(f"<li>{line}</li>" for line in lines) + "</ul>"


def _field(session: ReviewSession, index: int, field: Field) -> str:
    value = getattr(session.draft(index), field.value)
    shown = getattr(session.items[index].shown, field.value)
    label = "Project" if field is Field.PROJECT else "Work type"
    choices = "".join(
        f'<button class="{"on" if choice == value else ""}" data-set="{field.value}"'
        f' data-value="{escape(choice or "")}">{escape(choice or NONE)}</button>'
        for choice in field_values(session, index, field)
    )
    changed = "" if value == shown else f" (suggested: {escape(shown or NONE)})"
    return (
        f'<div class="field" data-field="{field.value}">{label}:'
        f' <span class="value">{escape(value or NONE)}</span>{changed}'
        f'<div class="choices">{choices}</div></div>'
    )


def _marks(mark: AuditMark | None) -> str:
    buttons = "".join(
        f'<button class="{"on" if m is mark else ""}" data-command="mark-{n}">'
        f"{n} {escape(m.value)}</button>"
        for n, m in enumerate(AuditMark, start=1)
    )
    return f'<div class="marks">{buttons}</div>'


def _compare(session: ReviewSession, index: int) -> str:
    item = session.items[index]
    pick = session.draft(index).pick
    rows = "".join(
        f'<tr><td><button class="pick {"on" if option.model == pick else ""}"'
        f' data-command="mark-{n}">{n}</button></td>'
        f"<td>{escape(option.project or NONE)}</td><td>{escape(option.work_type or NONE)}</td>"
        f"<td>{'' if option.confidence is None else f'{option.confidence:.2f}'}</td>"
        f"<td>{escape(option.summary or '')}{escape(option.problem or '')}</td></tr>"
        for n, option in enumerate(item.options, start=1)
    )
    return (
        f"<p>Label: <b>{escape(item.shown.project or NONE)}</b> /"
        f" <b>{escape(item.shown.work_type or NONE)}</b></p>"
        "<table><tr><th>pick</th><th>project</th><th>work type</th><th>confidence</th>"
        f"<th>summary</th></tr>{rows}</table>"
    )


def _script_json(value: object) -> str:
    return json.dumps(value).replace("<", "\\u003c")


def _document(title: str, queue: str, body: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head>"
        f'<body data-queue="{escape(queue)}">{body}</body></html>'
    )
