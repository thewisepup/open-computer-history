from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Protocol

from computer_history.host import COMMAND_NAME
from computer_history.text import clean_text

OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
MODEL = "openai/gpt-oss-120b"  # provisional: the model eval in issue 299 picks the final one
REASONING: Mapping[str, object] = {"effort": "low"}
PROVIDER_ROUTING: Mapping[str, object] = {
    "zdr": True,
    "data_collection": "deny",
    "require_parameters": True,
    "allow_fallbacks": True,
    "sort": "price",
}
CALL_TIMEOUT_SECONDS = 120
RATE_LIMITED = 429
MAX_ERROR_DETAIL = 200
CUT_OFF_FINISH = "length"


class ModelCallFailed(Exception):
    """A call to the model that brought back no reply."""


class ModelTimeout(ModelCallFailed):
    """The model did not answer within the call's timeout."""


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
    """The reply's text with the tokens and cost OpenRouter reported for it, and whether the
    output-token cap cut it off."""

    text: str
    prompt_tokens: int
    completion_tokens: int
    cost: float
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


def post_json(url: str, headers: Mapping[str, str], body: bytes, timeout: float) -> HttpAnswer:
    """POST a body and return the status and body of the answer, whatever its status."""
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return HttpAnswer(response.status, response.read())
    except urllib.error.HTTPError as exc:
        with exc:
            return HttpAnswer(exc.code, exc.read())
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise exc.reason from exc
        raise


class OpenRouterClient:
    """The model on OpenRouter, every call carrying the routing, the strict schema, the timeout
    and the output-token cap."""

    def __init__(self, api_key: str, *, transport: Transport = post_json) -> None:
        self._api_key = api_key
        self._transport = transport

    def complete(self, request: ModelRequest) -> ModelReply:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "User-Agent": COMMAND_NAME,
        }
        body = json.dumps(_body(request)).encode()
        try:
            answer = self._transport(OPENROUTER_URL, headers, body, CALL_TIMEOUT_SECONDS)
        except TimeoutError as exc:
            raise ModelTimeout(f"OpenRouter did not answer within {CALL_TIMEOUT_SECONDS}s") from exc
        except OSError as exc:
            detail = self._without_key(str(exc))
            raise ModelCallFailed(f"could not reach OpenRouter: {detail}") from None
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


def _body(request: ModelRequest) -> dict[str, object]:
    return {
        "model": MODEL,
        "messages": [{"role": m.role.value, "content": m.content} for m in request.messages],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": request.schema_name, "strict": True, "schema": request.schema},
        },
        "max_tokens": request.max_tokens,
        "reasoning": dict(REASONING),
        "provider": dict(PROVIDER_ROUTING),
        "usage": {"include": True},
    }


def _reply(body: bytes) -> ModelReply:
    try:
        found = json.loads(body)
        choice = found["choices"][0]
        usage = found["usage"]
        error = choice.get("error")
        text = choice["message"]["content"] or ""
        reply = ModelReply(
            text=str(text),
            prompt_tokens=int(usage["prompt_tokens"]),
            completion_tokens=int(usage["completion_tokens"]),
            cost=float(usage["cost"]),
            cut_off=choice.get("finish_reason") == CUT_OFF_FINISH,
        )
    except (ValueError, TypeError, KeyError, IndexError, AttributeError) as exc:
        raise ModelCallFailed(
            "OpenRouter's answer is not a chat completion with its usage and cost"
        ) from exc
    if error:
        raise ModelCallFailed("OpenRouter's provider failed partway through the reply")
    return reply
