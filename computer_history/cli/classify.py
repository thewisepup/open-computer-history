from __future__ import annotations

import argparse
import logging

from computer_history.classify import (
    OpenRouterClient,
    RunReport,
    classify_once,
    read_settings,
    require_api_key,
)
from computer_history.cli import formatting
from computer_history.cli.db import store_unavailable
from computer_history.logs import fields
from computer_history.sources.capture_spool import agent_config_path
from computer_history.store import Purpose, WindowOutcome, open_store

log = logging.getLogger(__name__)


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
    settings = read_settings(agent_config_path(store.path))
    for problem in settings.problems:
        log.warning("classifier config problem", extra=fields(error=problem))
    with store:
        client = OpenRouterClient(require_api_key(args.host, args.profile))
        report = classify_once(
            conn,
            client,
            args.host,
            now=formatting.utc_now(),
            horizon=settings.horizon,
            cap=settings.cap,
        )
    for line in report_lines(report):
        print(line)
    for problem in settings.problems:
        print(f"  config problem: {problem}")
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
        *_capped_lines(report),
    ]


def _capped_lines(report: RunReport) -> list[str]:
    if report.capped is None:
        return []
    left = report.windows[WindowOutcome.CAPPED]
    return [
        f"  capped: the {report.capped.limit.value} spend cap is reached;"
        f" {left} {formatting.plural('window', left)} left until"
        f" {formatting.when(report.capped.until)}"
    ]
