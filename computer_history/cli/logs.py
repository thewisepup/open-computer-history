from __future__ import annotations

import argparse
import json
import os
import sys

from computer_history.logs import LogRecords, log_files, text_line


def cmd_logs(args: argparse.Namespace) -> int:
    log_dir = args.log_dir
    if not any(path.stat().st_size for path in log_files(log_dir)):
        print(f"no log records yet in {log_dir}", file=sys.stderr)
        return 0
    records = LogRecords(
        log_dir, since=args.since, level=args.level, run=args.run, logger=args.logger
    )
    try:
        for doc in records:
            print(json.dumps(doc) if args.json else text_line(doc, with_run=True))
        sys.stdout.flush()
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 0
    if lines := records.unreadable_lines:
        what = "line that is" if lines == 1 else "lines that are"
        print(f"skipped {lines:,} log {what} not a JSON record with a time", file=sys.stderr)
    if files := records.vanished_files:
        what = "file that was" if files == 1 else "files that were"
        print(f"skipped {files} log {what} rotated away before being read", file=sys.stderr)
    return 0
