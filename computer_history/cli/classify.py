from __future__ import annotations

import argparse

from computer_history.classify import (
    OpenRouterClient,
    RunReport,
    classify_once,
    require_api_key,
)
from computer_history.cli import formatting
from computer_history.cli.db import store_unavailable
from computer_history.store import Purpose, WindowOutcome, open_store


def classify_arguments(sub: argparse.ArgumentParser) -> None:
    sub.add_argument(
        "--once",
        action="store_true",
        required=True,
        help="one run over every settled classification window not yet decided",
    )


def cmd_classify(args: argparse.Namespace) -> int:
    store = open_store(args.database, Purpose.WRITE_EXISTING)
    conn = store.conn
    if conn is None:
        return store_unavailable(store)
    with store:
        client = OpenRouterClient(require_api_key(args.host, args.profile))
        report = classify_once(conn, client, now=formatting.utc_now())
    for line in report_lines(report):
        print(line)
    return 0


def report_lines(report: RunReport | None) -> list[str]:
    if report is None:
        return ["Nothing to classify: ActivityWatch has settled no time yet."]
    span = f"{formatting.when(report.start)} to {formatting.when(report.end)}"
    if report.run_id is None:
        return [f"Nothing to classify: every settled window from {span} is decided."]
    counts = ", ".join(
        f"{report.windows[outcome]} {outcome.value}"
        for outcome in WindowOutcome
        if report.windows[outcome]
    )
    windows = report.windows.total()
    return [
        f"Classified {windows} {formatting.plural('window', windows)} from {span}"
        f" (run {report.run_id}): {counts}",
        f"  {report.calls} model {formatting.plural('call', report.calls)},"
        f" {report.input_tokens} input and {report.output_tokens} output tokens,"
        f" ${report.cost:.4f}",
        f"  {report.blocks} {formatting.plural('block', report.blocks)} rebuilt",
    ]
