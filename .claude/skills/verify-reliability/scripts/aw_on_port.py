"""verify-computer-history's fake ActivityWatch, seeded alike, on a port chosen in advance."""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "verify-computer-history" / "scripts"))

import fake_aw  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--log", type=Path, required=True)
    args = parser.parse_args()
    store = fake_aw.Store(datetime.now(UTC))
    handler = fake_aw.handler(store, args.run_id, args.log)
    ThreadingHTTPServer(("127.0.0.1", args.port), handler).serve_forever()


if __name__ == "__main__":
    main()
