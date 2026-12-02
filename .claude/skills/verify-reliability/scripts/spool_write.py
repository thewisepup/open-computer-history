"""One finished spool file of records timed from now, built from the fixture's capture and slept.

Each spec is KIND@OFFSET or KIND@FROM..TO/STEP, with offsets like -20m, +1h, 0s, -90s:
  capture@-30m..-20m/30s   a capture every 30s from 30 to 20 minutes ago (both ends included)
  slept@-20m               one slept record 20 minutes ago (also woke, paused, resumed)
The file is named for --name (an offset, default now), 1ms later while that name is taken.
"""

from __future__ import annotations

import argparse
import json
import re
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

OFFSET = re.compile(r"^([+-]?\d+)([smhd])$")
UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}
MOMENT_KINDS = ("slept", "woke", "paused", "resumed")


def offset(text: str) -> timedelta:
    found = OFFSET.match(text)
    if found is None:
        raise SystemExit(f"spool_write: '{text}' is not an offset like -20m, +1h or 0s")
    return timedelta(**{UNITS[found[2]]: int(found[1])})


def templates(fixture: Path) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for line in fixture.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record["kind"] == "capture" and record["trigger"] == "app":
            found.setdefault("capture", record)
        if record["kind"] == "slept":
            found.setdefault("moment", record)
    return found


def times(spec: str, now: datetime) -> tuple[str, list[datetime]]:
    kind, _, when = spec.partition("@")
    if not when:
        raise SystemExit(f"spool_write: '{spec}' is not KIND@OFFSET or KIND@FROM..TO/STEP")
    if ".." not in when:
        return kind, [now + offset(when)]
    span, _, step = when.partition("/")
    start, _, end = span.partition("..")
    first, last, every = now + offset(start), now + offset(end), offset(step or "30s")
    if every <= timedelta(0):
        raise SystemExit(f"spool_write: the step in '{spec}' must be positive")
    found = []
    while first <= last:
        found.append(first)
        first += every
    return kind, found


def record(kind: str, at: datetime, base: dict[str, dict]) -> dict:
    if kind == "capture":
        made = dict(base["capture"])
    elif kind in MOMENT_KINDS:
        made = dict(base["moment"], kind=kind)
    else:
        raise SystemExit(f"spool_write: kind '{kind}' is not capture, {', '.join(MOMENT_KINDS)}")
    made["id"] = str(uuid.uuid4())
    made["captured_at"] = iso(at)
    return made


def iso(at: datetime) -> str:
    return at.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--spool", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--name", default="0s")
    parser.add_argument("specs", nargs="+")
    args = parser.parse_args()
    now = datetime.now(UTC)
    base = templates(args.fixture)
    lines = []
    for spec in args.specs:
        kind, moments = times(spec, now)
        lines += [record(kind, at, base) for at in moments]
    lines.sort(key=lambda r: r["captured_at"])
    named = now + offset(args.name)
    args.spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    while (path := args.spool / f"{named.strftime('%Y%m%dT%H%M%S.%f')[:-3]}Z.jsonl").exists():
        named += timedelta(milliseconds=1)
    text = "".join(
        json.dumps(r, ensure_ascii=False, separators=(",", ":"), sort_keys=True) + "\n"
        for r in lines
    )
    path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    kinds = sorted({r["kind"] for r in lines})
    first, last = lines[0]["captured_at"], lines[-1]["captured_at"]
    print(f"{path.name}: {len(lines)} records ({', '.join(kinds)}) from {first} to {last}")


if __name__ == "__main__":
    main()
