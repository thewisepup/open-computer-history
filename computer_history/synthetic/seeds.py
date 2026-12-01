from __future__ import annotations

import hashlib
import random


def part_random(seed: int, part: str) -> random.Random:
    digest = hashlib.sha256(f"{seed}:{part}".encode()).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))
