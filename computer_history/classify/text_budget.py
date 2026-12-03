from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Mapping, Sequence

from computer_history.classify.windows import AppTime, CapturedText, TextKind

DEFAULT_TEXT_BUDGET = 2000
RUN_WORDS = 8
MIN_APP_TOKENS = 200
MIN_APP_SECONDS = 30
CHARS_PER_TOKEN = 4
GAP = "…"
SEARCH_STEPS = 60


def app_texts(
    apps: Sequence[AppTime], captures: Sequence[CapturedText], budget: int
) -> dict[str, str]:
    """Each app's captured text cut to the 8-word runs the window had not shown yet, within the
    app's share of the window's token budget, a cut marked with the tokens it dropped."""
    novel = _novel_by_app(captures)
    allowed = _shares(
        {app: tokens(text) for app, text in novel.items()},
        {app.app: app.seconds for app in apps},
        budget,
    )
    return {app: _cut(text, allowed[app]) for app, text in novel.items()}


def tokens(text: str) -> int:
    """About how many tokens the text costs."""
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def _novel_by_app(captures: Sequence[CapturedText]) -> dict[str, str]:
    seen: set[tuple[str, ...]] = set()
    pieces: dict[str, list[str]] = defaultdict(list)
    ordered = sorted(captures, key=lambda capture: capture.at)
    for kind in (TextKind.WINDOW, TextKind.RECOGNIZED):
        for capture in ordered:
            if capture.kind is kind and (kept := _novel_runs(capture.text.split(), seen)):
                pieces[capture.app].append(kept)
    return {app: f" {GAP} ".join(parts) for app, parts in pieces.items()}


def _novel_runs(words: Sequence[str], seen: set[tuple[str, ...]]) -> str:
    keys = [word.casefold() for word in words]
    if len(keys) < RUN_WORDS:
        run = tuple(keys)
        if not run or run in seen:
            return ""
        seen.add(run)
        return " ".join(words)
    keep = [False] * len(words)
    for i in range(len(keys) - RUN_WORDS + 1):
        run = tuple(keys[i : i + RUN_WORDS])
        if run not in seen:
            seen.add(run)
            keep[i : i + RUN_WORDS] = [True] * RUN_WORDS
    spans: list[list[str]] = []
    for i, word in enumerate(words):
        if keep[i]:
            if i and keep[i - 1]:
                spans[-1].append(word)
            else:
                spans.append([word])
    return f" {GAP} ".join(" ".join(span) for span in spans)


def _shares(
    demands: Mapping[str, int], seconds: Mapping[str, float], budget: int
) -> dict[str, int]:
    """Each app's tokens: its attended-time share of the budget, at least the per-app minimum
    for an app attended 30 seconds or more, and never more than it asks for."""
    if sum(demands.values()) <= budget:
        return dict(demands)
    floored = [app for app in demands if seconds.get(app, 0) >= MIN_APP_SECONDS]
    floor = min(MIN_APP_TOKENS, budget // len(floored)) if floored else 0

    def given(rate: float) -> dict[str, float]:
        return {
            app: min(asked, max(floor if app in floored else 0, rate * seconds.get(app, 0)))
            for app, asked in demands.items()
        }

    low, high = 0.0, float(max(demands.values())) / min(s for s in seconds.values() if s > 0)
    for _ in range(SEARCH_STEPS):
        middle = (low + high) / 2
        low, high = (middle, high) if sum(given(middle).values()) <= budget else (low, middle)
    return {app: math.floor(share) for app, share in given(low).items()}


def _cut(text: str, allowed: int) -> str:
    total = tokens(text)
    if total <= allowed:
        return text
    limit = max(allowed, 0) * CHARS_PER_TOKEN
    head = text[:limit]
    if not text[limit].isspace() and any(c.isspace() for c in head):
        head = head.rsplit(None, 1)[0]
    head = head.rstrip()
    marker = f"[…{total - tokens(head)} tokens cut]"
    return f"{head} {marker}" if head else marker
