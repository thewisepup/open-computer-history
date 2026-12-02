"""Writes one finished spool file of records timed from now, built from the fixture's records."""

from __future__ import annotations

import argparse
import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from computer_history.sources.capture_spool import (
    CAPTURE_KIND,
    PAUSED_KIND,
    RESUMED_KIND,
    SLEPT_KIND,
    WOKE_KIND,
)

FIXTURE = Path(__file__).resolve().parents[4] / "fixtures" / "spool" / "records.jsonl"
OFFSET = re.compile(r"^([+-]?\d+)([smhd])$")
UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
TEXTLESS_KINDS = (SLEPT_KIND, WOKE_KIND, PAUSED_KIND, RESUMED_KIND)


def parse_offset(text: str) -> timedelta:
    found = OFFSET.match(text)
    if found is None:
        raise SystemExit(f"spool_write: '{text}' is not an offset like -20m, +1h or 0s")
    return timedelta(**{UNITS[found[2]]: int(found[1])})


def fixture_templates() -> dict[str, dict]:
    found: dict[str, dict] = {}
    for line in FIXTURE.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record["kind"] == CAPTURE_KIND and record["trigger"] == "app":
            found.setdefault(CAPTURE_KIND, record)
        if record["kind"] == SLEPT_KIND:
            found.setdefault(SLEPT_KIND, record)
    return found


def parse_spec(spec: str, now: datetime) -> tuple[str, list[datetime]]:
    kind, _, when = spec.partition("@")
    if not when:
        raise SystemExit(f"spool_write: '{spec}' is not KIND@OFFSET or KIND@FROM..TO/STEP")
    if ".." not in when:
        return kind, [now + parse_offset(when)]
    span, _, step = when.partition("/")
    start, _, end = span.partition("..")
    first, last = now + parse_offset(start), now + parse_offset(end)
    every = parse_offset(step or "30s")
    if every <= timedelta(0):
        raise SystemExit(f"spool_write: the step in '{spec}' must be positive")
    found = []
    while first <= last:
        found.append(first)
        first += every
    return kind, found


def build_record(kind: str, at: datetime, templates: dict[str, dict]) -> dict:
    if kind == CAPTURE_KIND:
        made = dict(templates[CAPTURE_KIND])
    elif kind in TEXTLESS_KINDS:
        made = dict(templates[SLEPT_KIND], kind=kind)
    else:
        known = ", ".join((CAPTURE_KIND, *TEXTLESS_KINDS))
        raise SystemExit(f"spool_write: kind '{kind}' is not one of {known}")
    made["id"] = str(uuid.uuid4())
    made["captured_at"] = at.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return made


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spool", type=Path, required=True)
    parser.add_argument("--name", default="0s")
    parser.add_argument("specs", nargs="+")
    args = parser.parse_args()
    now = datetime.now(UTC)
    templates = fixture_templates()
    records = []
    for spec in args.specs:
        kind, moments = parse_spec(spec, now)
        records += [build_record(kind, at, templates) for at in moments]
    if not records:
        raise SystemExit("spool_write: the specs give no records (is FROM after TO?)")
    records.sort(key=lambda r: r["captured_at"])
    named = now + parse_offset(args.name)
    args.spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    while (path := args.spool / f"{named.strftime('%Y%m%dT%H%M%S.%f')[:-3]}Z.jsonl").exists():
        named += timedelta(milliseconds=1)
    text = "".join(
        json.dumps(r, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n"
        for r in records
    )
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    kinds = sorted({r["kind"] for r in records})
    first, last = records[0]["captured_at"], records[-1]["captured_at"]
    print(f"{path.name}: {len(records)} records ({', '.join(kinds)}) from {first} to {last}")


if __name__ == "__main__":
    main()
