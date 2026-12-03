"""Model clients for tests: one serves scripted replies and failures in order, one labels every
window it is asked about; both record each request."""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from typing import Any

from computer_history.classify import (
    CALL_TIMEOUT_SECONDS,
    ModelCallFailed,
    ModelClient,
    ModelRateLimited,
    ModelReply,
    ModelRequest,
    ModelTimeout,
    Usage,
)

DEFAULT_COST = 0.0004
DEFAULT_PROMPT_TOKENS = 20_000
DEFAULT_COMPLETION_TOKENS = 300
MALFORMED_TEXT = '{"labels": [{"window": "2026-11-17T10:00:00Z", "project": }]}'
CUT_OFF_TEXT = '{"labels": [{"window": "2026-11-17T10:00:00Z", "summary": "Writing the'

Scripted = ModelReply | ModelCallFailed


def reply(
    text: str,
    *,
    cost: float = DEFAULT_COST,
    prompt_tokens: int = DEFAULT_PROMPT_TOKENS,
    completion_tokens: int = DEFAULT_COMPLETION_TOKENS,
    cut_off: bool = False,
) -> ModelReply:
    return ModelReply(text, Usage(prompt_tokens, completion_tokens, cost), cut_off)


def malformed(*, cost: float = DEFAULT_COST) -> ModelReply:
    """A reply whose text is not JSON."""
    return reply(MALFORMED_TEXT, cost=cost)


def cut_off(*, cost: float = DEFAULT_COST) -> ModelReply:
    """A reply the output-token cap ended partway through."""
    return reply(CUT_OFF_TEXT, cost=cost, cut_off=True)


def timed_out() -> ModelTimeout:
    return ModelTimeout(f"OpenRouter did not answer within {CALL_TIMEOUT_SECONDS}s")


def rate_limited() -> ModelRateLimited:
    return ModelRateLimited("OpenRouter is rate-limiting calls: Rate limit exceeded")


class FakeModel(ModelClient):
    """Answers each call with the next scripted reply, or raises the next scripted failure."""

    def __init__(self, *script: Scripted) -> None:
        self.script = list(script)
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        if not self.script:
            raise AssertionError(
                f"the model was called {len(self.requests)} times, more than scripted"
            )
        answer = self.script.pop(0)
        if isinstance(answer, ModelCallFailed):
            raise answer
        return answer


class NoLiveModel(ModelClient):
    """Stands in for the live OpenRouter client in every test, refusing every call."""

    def __init__(self, api_key: str, **options: object) -> None:
        self.api_key = api_key

    def complete(self, request: ModelRequest) -> ModelReply:
        raise AssertionError("a test reached for the live model: pass a fake model client")


Label = dict[str, object]


def batch_windows(request: ModelRequest) -> list[str]:
    """The window starts a request asks the model to label, from its reply schema."""
    found: Any = request.schema
    return list(found["properties"]["labels"]["items"]["properties"]["window"]["enum"])


def label(
    window: str,
    project: str = "none",
    *,
    confidence: float = 0.9,
    summary: str = "Worked on it",
    tags: Sequence[str] = (),
) -> Label:
    return {
        "window": window,
        "project": project,
        "confidence": confidence,
        "summary": summary,
        "tags": list(tags),
    }


def labels_reply(*labels: Label, cost: float = DEFAULT_COST) -> ModelReply:
    return reply(json.dumps({"labels": list(labels)}), cost=cost)


class LabellingModel(ModelClient):
    """Answers every call by labelling each window it asks about with the answer function's
    label, at the given cost per call."""

    def __init__(
        self, answer: Callable[[str], Label] = label, *, cost: float = DEFAULT_COST
    ) -> None:
        self.answer = answer
        self.cost = cost
        self.requests: list[ModelRequest] = []

    def complete(self, request: ModelRequest) -> ModelReply:
        self.requests.append(request)
        labels = (self.answer(window) for window in batch_windows(request))
        return labels_reply(*labels, cost=self.cost)
