from __future__ import annotations

import http.client
import json
import time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Protocol, cast

from computer_history.host import COMMAND_NAME
from computer_history.text import clean_text

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
MODEL = "openai/gpt-oss-120b"
PROVIDER_ROUTING: Mapping[str, object] = {
    "zdr": True,
    "data_collection": "deny",
    "require_parameters": True,
    "allow_fallbacks": True,
    "sort": "price",
}
CALL_TIMEOUT_SECONDS = 120
READ_CHUNK_BYTES = 65536
RATE_LIMITED = 429
MAX_ERROR_DETAIL = 200
CUT_OFF_FINISH = "length"


class ReasoningEffort(Enum):
    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


REASONING_EFFORT = ReasoningEffort.LOW


@dataclass(frozen=True)
class Usage:
    """The tokens and cost OpenRouter reported for one call, the reasoning tokens (None when it
    reported none) counted among the completion tokens."""

    prompt_tokens: int
    completion_tokens: int
    cost: float
    reasoning_tokens: int | None = None


class ModelCallFailed(Exception):
    """A call to the model that brought back no reply, with the usage OpenRouter reported for it
    when it reported any."""

    def __init__(self, message: str, usage: Usage | None = None) -> None:
        super().__init__(message)
        self.usage = usage


class ModelTimeout(ModelCallFailed):
    """The model did not answer within the call's timeout."""


class ModelUnreachable(ModelCallFailed):
    """OpenRouter could not be reached, as when the network is not back yet after a wake."""


class ModelRateLimited(ModelCallFailed):
    """OpenRouter refused the call for going over its rate limit."""


class Role(Enum):
    SYSTEM = "system"
    USER = "user"


@dataclass(frozen=True)
class Message:
    role: Role
    content: str


@dataclass(frozen=True)
class ModelRequest:
    """One call: its messages, the JSON schema the reply must follow, and the most output tokens
    the reply may use."""

    messages: tuple[Message, ...]
    schema_name: str
    schema: Mapping[str, object]
    max_tokens: int


@dataclass(frozen=True)
class ModelReply:
    """The reply's text with the usage OpenRouter reported for it, and whether the output-token
    cap cut it off."""

    text: str
    usage: Usage
    cut_off: bool


class ModelClient(Protocol):
    def complete(self, request: ModelRequest) -> ModelReply:
        """Send one request to the model and return its reply."""
        ...


@dataclass(frozen=True)
class HttpAnswer:
    status: int
    body: bytes


Transport = Callable[[str, Mapping[str, str], bytes, float], HttpAnswer]


def post_json(
    url: str,
    headers: Mapping[str, str],
    body: bytes,
    timeout: float,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> HttpAnswer:
    """POST a body over HTTPS and return the status and body of the answer, whatever its status,
    raising TimeoutError when the whole exchange is not done within the timeout."""
    deadline = clock() + timeout
    parts = urllib.parse.urlsplit(url)
    connection = http.client.HTTPSConnection(parts.netloc, timeout=timeout)
    try:
        connection.connect()
        _wait_at_most(connection, deadline, clock)
        connection.request("POST", parts.path, body=body, headers=dict(headers))
        _wait_at_most(connection, deadline, clock)
        response = connection.getresponse()
        chunks: list[bytes] = []
        while True:
            _wait_at_most(connection, deadline, clock)
            chunk = response.read1(READ_CHUNK_BYTES)
            if not chunk:
                return HttpAnswer(response.status, b"".join(chunks))
            chunks.append(chunk)
    finally:
        connection.close()


def _wait_at_most(
    connection: http.client.HTTPSConnection, deadline: float, clock: Callable[[], float]
) -> None:
    """Let the connection's next read or write wait only until the deadline, which has to be
    ahead."""
    remaining = deadline - clock()
    if remaining <= 0:
        raise TimeoutError("the answer was not complete by the deadline")
    connection.sock.settimeout(remaining)


class OpenRouterClient:
    """A model on OpenRouter, every call carrying the routing, the strict schema, the timeout,
    the output-token cap and the reasoning effort."""

    def __init__(
        self,
        api_key: str,
        *,
        model: str = MODEL,
        reasoning: ReasoningEffort = REASONING_EFFORT,
        transport: Transport = post_json,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._reasoning = reasoning
        self._transport = transport

    def complete(self, request: ModelRequest) -> ModelReply:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "User-Agent": COMMAND_NAME,
        }
        body = json.dumps(_body(request, self._model, self._reasoning)).encode()
        try:
            answer = self._transport(OPENROUTER_URL, headers, body, CALL_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            raise ModelTimeout(f"OpenRouter did not answer within {CALL_TIMEOUT_SECONDS}s") from exc
        except OSError as exc:
            detail = self._without_key(str(exc))
            raise ModelUnreachable(f"could not reach OpenRouter: {detail}") from None
        except http.client.HTTPException as exc:
            detail = self._without_key(f"{type(exc).__name__}: {exc}")
            raise ModelCallFailed(f"could not read OpenRouter's answer: {detail}") from None
        if answer.status == RATE_LIMITED:
            raise ModelRateLimited(f"OpenRouter is rate-limiting calls: {self._detail(answer)}")
        if answer.status != 200:
            raise ModelCallFailed(f"OpenRouter answered {answer.status}: {self._detail(answer)}")
        return _reply(answer.body)

    def _detail(self, answer: HttpAnswer) -> str:
        """The error message in OpenRouter's answer, shortened, without the key."""
        try:
            found = json.loads(answer.body)["error"]["message"]
        except (ValueError, TypeError, KeyError):
            found = None
        text = clean_text(found, MAX_ERROR_DETAIL) if isinstance(found, str) else None
        return self._without_key(text or "no error message")

    def _without_key(self, text: str) -> str:
        return text.replace(self._api_key, "[key]") if self._api_key else text


def wire_messages(messages: Sequence[Message]) -> list[dict[str, str]]:
    """The messages as the request body carries them."""
    return [{"role": m.role.value, "content": m.content} for m in messages]


def _body(request: ModelRequest, model: str, reasoning: ReasoningEffort) -> dict[str, object]:
    return {
        "model": model,
        "messages": wire_messages(request.messages),
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": request.schema_name, "strict": True, "schema": request.schema},
        },
        "max_tokens": request.max_tokens,
        "reasoning": {"effort": reasoning.value},
        "provider": dict(PROVIDER_ROUTING),
        "usage": {"include": True},
    }


def _reply(body: bytes) -> ModelReply:
    try:
        found: object = json.loads(body)
    except ValueError as exc:
        raise ModelCallFailed("OpenRouter's answer is not JSON") from exc
    answer = _object(found)
    choices = answer.get("choices") if answer is not None else None
    choice = (
        _object(cast(list[object], choices)[0]) if isinstance(choices, list) and choices else None
    )
    if answer is None or choice is None:
        raise ModelCallFailed("OpenRouter's answer is not a chat completion")
    usage = _usage(answer.get("usage"))
    if choice.get("error"):
        raise ModelCallFailed("OpenRouter's provider failed partway through the reply", usage)
    if usage is None:
        raise ModelCallFailed("OpenRouter reported no usage and cost for the reply")
    message = _object(choice.get("message"))
    content = message.get("content", "") if message is not None else None
    if not isinstance(content, str | None):
        raise ModelCallFailed(
            "OpenRouter's reply has an unexpected shape: its content is not text", usage
        )
    if message is None:
        raise ModelCallFailed(
            "OpenRouter's reply has an unexpected shape: it has no message", usage
        )
    return ModelReply(content or "", usage, cut_off=choice.get("finish_reason") == CUT_OFF_FINISH)


def _object(value: object) -> Mapping[str, object] | None:
    return cast(Mapping[str, object], value) if isinstance(value, dict) else None


def _usage(value: object) -> Usage | None:
    """The reported usage, or None when it is missing or not numbers."""
    usage = _object(value)
    if usage is None:
        return None
    prompt, completion, cost = (
        usage.get(name) for name in ("prompt_tokens", "completion_tokens", "cost")
    )
    if not (
        isinstance(prompt, int) and isinstance(completion, int) and isinstance(cost, int | float)
    ):
        return None
    details = _object(usage.get("completion_tokens_details"))
    reasoning = details.get("reasoning_tokens") if details is not None else None
    counted = reasoning if isinstance(reasoning, int) and not isinstance(reasoning, bool) else None
    return Usage(prompt, completion, float(cost), counted)
