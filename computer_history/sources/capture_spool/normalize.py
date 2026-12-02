from __future__ import annotations

import json
from collections.abc import Mapping
from types import MappingProxyType

from computer_history.sources.capture_spool.record import (
    MOMENT_KINDS,
    SCREENSHOT_SOURCE,
    WINDOW_TEXT_SOURCE,
    RecordKind,
    parse_record,
)
from computer_history.sources.contract import StreamProjector
from computer_history.store import Signal
from computer_history.text import clean_text

MAX_WINDOW_TEXT_LENGTH = 10_000
MAX_RECOGNIZED_TEXT_LENGTH = 10_000
CAPTURE_EXTRA_KEYS = (
    "bundle_id",
    "trigger",
    "text_sha256",
    "full_text_bytes",
    "text_cut_off",
    "timed_out",
)
SCREENSHOT_EXTRA_KEYS = ("image_path", "image_bytes", "status", "capture_id", "perceptual_hash")


def project_capture(payload: str) -> Signal | None:
    """The signal for a capture, slept or woke record, or None for excluded, paused and resumed."""
    record = parse_record(payload)
    if record.kind in MOMENT_KINDS:
        return Signal(extras=json.dumps({"kind": record.kind.value}))
    if record.kind is not RecordKind.CAPTURE:
        return None
    data = record.fields
    extras = {key: data[key] for key in CAPTURE_EXTRA_KEYS if data.get(key) is not None}
    return Signal(
        app=clean_text(data.get("app_name")),
        title=clean_text(data.get("window_title")),
        text=clean_text(data.get("text"), MAX_WINDOW_TEXT_LENGTH),
        extras=json.dumps(extras, sort_keys=True) if extras else None,
    )


def project_screenshot(payload: str) -> Signal:
    data = parse_record(payload).fields
    extras = {key: data[key] for key in SCREENSHOT_EXTRA_KEYS if data.get(key) is not None}
    return Signal(
        app=clean_text(data.get("app_name")),
        title=clean_text(data.get("window_title")),
        text=clean_text(data.get("text"), MAX_RECOGNIZED_TEXT_LENGTH),
        extras=json.dumps(extras, sort_keys=True),
    )


PROJECTORS: Mapping[str, StreamProjector] = MappingProxyType(
    {WINDOW_TEXT_SOURCE: project_capture, SCREENSHOT_SOURCE: project_screenshot}
)
