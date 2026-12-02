from __future__ import annotations

import http.client
import io
import json
import urllib.error
import urllib.request
from collections.abc import Mapping
from email.message import Message as HttpHeaders
from typing import Any

import pytest
from fake_model import (
    CUT_OFF_TEXT,
    MALFORMED_TEXT,
    FakeModel,
    cut_off,
    malformed,
    rate_limited,
    reply,
    timed_out,
)

from computer_history.classify import (
    CALL_TIMEOUT_SECONDS,
    MODEL,
    OPENROUTER_URL,
    PROVIDER_ROUTING,
    HttpAnswer,
    Message,
    ModelCallFailed,
    ModelRateLimited,
    ModelReply,
    ModelRequest,
    ModelTimeout,
    OpenRouterClient,
    Role,
    Usage,
    post_json,
)
from computer_history.classify import client as model_client

KEY = "sk-or-v1-" + "0123456789abcdef" * 4
SCHEMA: Mapping[str, object] = {
    "type": "object",
    "properties": {"labels": {"type": "array", "items": {"type": "object"}}},
    "required": ["labels"],
    "additionalProperties": False,
}
REQUEST = ModelRequest(
    messages=(Message(Role.SYSTEM, "rules"), Message(Role.USER, "digests")),
    schema_name="window_labels",
    schema=SCHEMA,
    max_tokens=1800,
)


def completion(
    text: str | None = '{"labels": []}', finish: str = "stop", **usage: object
) -> dict[str, Any]:
    return {
        "id": "gen-1",
        "model": MODEL,
        "choices": [
            {"finish_reason": finish, "message": {"role": "assistant", "content": text}},
        ],
        "usage": {"prompt_tokens": 20512, "completion_tokens": 288, "cost": 0.00123} | usage,
    }


class StubTransport:
    def __init__(self, answer: HttpAnswer | Exception) -> None:
        self.answer = answer
        self.sent: list[tuple[str, dict[str, str], dict[str, Any], float]] = []

    def __call__(
        self, url: str, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> HttpAnswer:
        self.sent.append((url, dict(headers), json.loads(body), timeout))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def answering(status: int, body: object) -> StubTransport:
    return StubTransport(HttpAnswer(status, json.dumps(body).encode()))


def test_every_call_carries_the_routing_strict_schema_timeout_and_output_cap() -> None:
    transport = answering(200, completion())

    OpenRouterClient(KEY, transport=transport).complete(REQUEST)

    [(url, headers, body, timeout)] = transport.sent
    assert url == OPENROUTER_URL
    assert timeout == CALL_TIMEOUT_SECONDS
    assert headers["Authorization"] == f"Bearer {KEY}"
    assert body == {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": "rules"},
            {"role": "user", "content": "digests"},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "window_labels", "strict": True, "schema": SCHEMA},
        },
        "max_tokens": 1800,
        "reasoning": {"effort": "low"},
        "provider": {
            "zdr": True,
            "data_collection": "deny",
            "require_parameters": True,
            "allow_fallbacks": True,
            "sort": "price",
        },
        "usage": {"include": True},
    }
    assert body["provider"] == PROVIDER_ROUTING


def test_a_reply_brings_back_its_text_and_the_reported_tokens_and_cost() -> None:
    found = OpenRouterClient(KEY, transport=answering(200, completion())).complete(REQUEST)

    assert found == ModelReply('{"labels": []}', Usage(20512, 288, 0.00123), cut_off=False)


def test_a_reply_the_output_cap_ended_is_cut_off_and_still_reports_its_cost() -> None:
    answer = completion(CUT_OFF_TEXT, finish="length", completion_tokens=1800, cost=0.002)

    found = OpenRouterClient(KEY, transport=answering(200, answer)).complete(REQUEST)

    assert found == ModelReply(CUT_OFF_TEXT, Usage(20512, 1800, 0.002), cut_off=True)


def test_a_rate_limited_call_is_its_own_failure() -> None:
    transport = answering(429, {"error": {"code": 429, "message": "Rate limit exceeded"}})

    with pytest.raises(ModelRateLimited, match="Rate limit exceeded"):
        OpenRouterClient(KEY, transport=transport).complete(REQUEST)


def test_a_call_with_no_answer_in_time_is_a_timeout() -> None:
    transport = StubTransport(TimeoutError("timed out"))

    with pytest.raises(ModelTimeout, match=f"within {CALL_TIMEOUT_SECONDS}s"):
        OpenRouterClient(KEY, transport=transport).complete(REQUEST)


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (
            HttpAnswer(
                404, b'{"error": {"message": "No endpoints found matching your data policy"}}'
            ),
            "OpenRouter answered 404: No endpoints found matching your data policy",
        ),
        (HttpAnswer(502, b"<html>bad gateway</html>"), "OpenRouter answered 502: no error message"),
        (
            HttpAnswer(200, json.dumps({"choices": [], "usage": {}}).encode()),
            "not a chat completion",
        ),
        (
            HttpAnswer(
                200,
                json.dumps(
                    completion() | {"usage": {"prompt_tokens": 1, "completion_tokens": 2}}
                ).encode(),
            ),
            "reported no usage and cost",
        ),
        (
            HttpAnswer(200, json.dumps({"choices": completion()["choices"]}).encode()),
            "reported no usage and cost",
        ),
        (HttpAnswer(200, b"not json"), "not JSON"),
        (ConnectionRefusedError(61, "Connection refused"), "could not reach OpenRouter"),
        (
            http.client.IncompleteRead(b'{"cho', 900),
            "could not read OpenRouter's answer: IncompleteRead",
        ),
    ],
    ids=[
        "refused",
        "not-json-error",
        "no-choices",
        "no-cost",
        "no-usage",
        "not-json",
        "unreachable",
        "cut-short",
    ],
)
def test_an_answer_that_is_no_reply_is_a_failed_call(
    answer: HttpAnswer | Exception, message: str
) -> None:
    with pytest.raises(ModelCallFailed, match=message):
        OpenRouterClient(KEY, transport=StubTransport(answer)).complete(REQUEST)


def test_a_provider_failure_inside_the_reply_still_carries_the_reported_usage() -> None:
    answer = completion(None, finish="error", completion_tokens=40, cost=0.0007)
    answer["choices"][0]["error"] = {"code": 502, "message": "upstream died"}

    with pytest.raises(ModelCallFailed, match="partway through") as raised:
        OpenRouterClient(KEY, transport=answering(200, answer)).complete(REQUEST)

    assert raised.value.usage == Usage(20512, 40, 0.0007)


def test_content_in_parts_is_an_unexpected_shape_with_its_usage() -> None:
    answer = completion()
    answer["choices"][0]["message"]["content"] = [{"type": "text", "text": "{}"}]

    with pytest.raises(
        ModelCallFailed, match="unexpected shape: its content is not text"
    ) as raised:
        OpenRouterClient(KEY, transport=answering(200, answer)).complete(REQUEST)

    assert raised.value.usage == Usage(20512, 288, 0.00123)
    assert "[{" not in str(raised.value)


def test_the_key_never_appears_in_a_failure_even_when_openrouter_echoes_it() -> None:
    transport = answering(401, {"error": {"message": f"Bad key {KEY} for this account"}})

    with pytest.raises(ModelCallFailed) as raised:
        OpenRouterClient(KEY, transport=transport).complete(REQUEST)

    assert KEY not in str(raised.value)
    assert str(raised.value) == "OpenRouter answered 401: Bad key [key] for this account"


def test_post_json_returns_an_error_status_and_raises_a_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers: list[Exception] = [
        urllib.error.HTTPError(
            OPENROUTER_URL, 429, "Too Many Requests", HttpHeaders(), io.BytesIO(b"slow down")
        ),
        urllib.error.URLError(TimeoutError("timed out")),
    ]
    asked: list[tuple[urllib.request.Request, float]] = []

    def urlopen(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        asked.append((request, timeout))
        raise answers.pop(0)

    monkeypatch.setattr(model_client.urllib.request, "urlopen", urlopen)

    answer = post_json(OPENROUTER_URL, {"A": "b"}, b"{}", CALL_TIMEOUT_SECONDS)
    assert answer == HttpAnswer(429, b"slow down")
    with pytest.raises(TimeoutError):
        post_json(OPENROUTER_URL, {"A": "b"}, b"{}", CALL_TIMEOUT_SECONDS)
    request, timeout = asked[0]
    assert (request.get_method(), request.data, timeout) == ("POST", b"{}", CALL_TIMEOUT_SECONDS)


def test_the_fake_serves_scripted_replies_and_failures_in_order() -> None:
    model = FakeModel(
        malformed(), cut_off(), timed_out(), rate_limited(), reply('{"labels": []}', cost=1.75)
    )

    assert model.complete(REQUEST).text == MALFORMED_TEXT
    assert model.complete(REQUEST).cut_off
    with pytest.raises(ModelTimeout):
        model.complete(REQUEST)
    with pytest.raises(ModelRateLimited):
        model.complete(REQUEST)
    assert model.complete(REQUEST).usage.cost == 1.75
    with pytest.raises(AssertionError, match="more than scripted"):
        model.complete(REQUEST)
    assert model.requests == [REQUEST] * 6
