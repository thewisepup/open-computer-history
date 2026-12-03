from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from computer_history.sources.capture_spool import SPOOL_VERSION, RecordKind

SILENT_EDGES = (RecordKind.PAUSED, RecordKind.RESUMED, RecordKind.SLEPT, RecordKind.WOKE)


def spool_line(
    n: int | None, when: datetime, kind: RecordKind = RecordKind.CAPTURE, **fields: Any
) -> str:
    """One record of the kind as a spool line, with id n (or a random id) and fields overridden."""
    content = kind == RecordKind.CAPTURE
    record = {
        "version": SPOOL_VERSION,
        "id": str(uuid.uuid4()) if n is None else f"00000000-0000-4000-8000-{n:012x}",
        "captured_at": when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z",
        "kind": kind,
        "trigger": None if kind in SILENT_EDGES else "heartbeat",
        "app_name": None if kind in SILENT_EDGES else "Editor",
        "bundle_id": None,
        "window_title": "w" if content else None,
        "text": "t" if content else None,
        "text_sha256": "0" * 64 if content else None,
        "full_text_bytes": 1 if content else None,
        "text_cut_off": False if content else None,
        "timed_out": False if content else None,
    }
    record.update(fields)
    return json.dumps(record, sort_keys=True)
