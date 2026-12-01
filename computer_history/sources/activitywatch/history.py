from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta

from computer_history.sources.activitywatch.client import AWApi
from computer_history.sources.activitywatch.discovery import AWSource
from computer_history.sources.contract import JsonValue
from computer_history.store import to_utc

log = logging.getLogger(__name__)

_PROBE_GUARD = timedelta(microseconds=1)


def history_floor(buckets: Mapping[str, JsonValue], source: AWSource) -> datetime | None:
    """Local midnight on or before the earliest bucket creation time, if any."""
    created: list[datetime] = []
    for bucket_id in source.bucket_ids:
        meta = buckets.get(bucket_id)
        value = meta.get("created") if isinstance(meta, Mapping) else None
        when = _created_time(value)
        if when is None:
            log.warning(
                "bucket has no usable created time",
                extra={"bucket": bucket_id, "bucket_created": repr(value)},
            )
        else:
            created.append(when)
    if not created:
        return None
    local = min(created).astimezone()
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(UTC)


def history_before(
    client: AWApi, source: AWSource, start: datetime
) -> tuple[tuple[str, datetime | None], ...]:
    """Each bucket with an event beginning before the start, and when the newest one began."""
    earlier: list[tuple[str, datetime | None]] = []
    for bucket_id in source.bucket_ids:
        found, began = _event_before(client, bucket_id, start)
        if found:
            earlier.append((bucket_id, began))
    return tuple(earlier)


def _created_time(value: object) -> datetime | None:
    if not isinstance(value, str | datetime):
        return None
    try:
        return to_utc(value)
    except ValueError:
        return None


def _event_before(client: AWApi, bucket_id: str, start: datetime) -> tuple[bool, datetime | None]:
    for raw in client.get_events(bucket_id, end=start - _PROBE_GUARD, limit=1):
        try:
            began = to_utc(raw["timestamp"])
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            log.warning(
                "malformed event before the start, taken as uncovered history",
                extra={"bucket": bucket_id, "start": start.isoformat(), "error": repr(exc)},
            )
            return True, None
        if began < start:
            return True, began
    return False, None
