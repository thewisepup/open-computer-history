from __future__ import annotations

import http.client
import itertools
import json
from collections.abc import Iterator, Mapping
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
    ReasoningEffort,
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


def test_an_eval_client_sends_its_own_model_and_reasoning_effort() -> None:
    transport = answering(200, completion())

    OpenRouterClient(
        KEY,
        model="anthropic/claude-haiku-5.5",
        reasoning=ReasoningEffort.MEDIUM,
        transport=transport,
    ).complete(REQUEST)

    [(_, _, body, _)] = transport.sent
    assert body["model"] == "anthropic/claude-haiku-5.5"
    assert body["reasoning"] == {"effort": "medium"}


def test_the_reasoning_tokens_reported_come_back_with_the_usage() -> None:
    answer = completion(completion_tokens_details={"reasoning_tokens": 120})

    found = OpenRouterClient(KEY, transport=answering(200, answer)).complete(REQUEST)

    assert found.usage == Usage(20512, 288, 0.00123, reasoning_tokens=120)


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


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeSocket:
    def __init__(self) -> None:
        self.timeouts: list[float] = []

    def settimeout(self, value: float) -> None:
        self.timeouts.append(value)


class FakeConnection:
    """An HTTPS connection whose answer arrives one chunk per read, each read taking a second."""

    def __init__(
        self, status: int, chunks: Iterator[bytes], clock: FakeClock, host: str, timeout: float
    ) -> None:
        self.status = status
        self.chunks = chunks
        self.clock = clock
        self.opened = (host, timeout)
        self.sock: FakeSocket | None = None
        self.sent: tuple[str, str, bytes, dict[str, str]] | None = None
        self.reads = 0
        self.closed = False

    def connect(self) -> None:
        self.sock = FakeSocket()

    def request(self, method: str, path: str, body: bytes, headers: dict[str, str]) -> None:
        self.sent = (method, path, body, headers)

    def getresponse(self) -> FakeConnection:
        return self

    def read1(self, _: int) -> bytes:
        self.reads += 1
        self.clock.now += 1
        return next(self.chunks, b"")

    def close(self) -> None:
        self.closed = True


def connections(
    monkeypatch: pytest.MonkeyPatch, status: int, chunks: Iterator[bytes], clock: FakeClock
) -> list[FakeConnection]:
    made: list[FakeConnection] = []

    def connect(host: str, timeout: float) -> FakeConnection:
        made.append(FakeConnection(status, chunks, clock, host, timeout))
        return made[-1]

    monkeypatch.setattr(model_client.http.client, "HTTPSConnection", connect)
    return made


def test_post_json_posts_over_https_and_returns_an_error_status_with_its_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    made = connections(monkeypatch, 429, iter([b'{"error"', b": 1}"]), clock)

    answer = post_json(OPENROUTER_URL, {"A": "b"}, b"{}", 120, clock=clock)

    assert answer == HttpAnswer(429, b'{"error": 1}')
    [connection] = made
    assert connection.opened == ("openrouter.ai", 120)
    assert connection.sent == ("POST", "/api/v1/chat/completions", b"{}", {"A": "b"})
    assert connection.sock is not None and connection.sock.timeouts == [120, 120, 120, 119, 118]
    assert connection.closed


def test_post_json_gives_up_on_an_answer_still_trickling_in_at_its_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = FakeClock()
    made = connections(monkeypatch, 200, itertools.repeat(b" "), clock)

    with pytest.raises(TimeoutError, match="not complete by the deadline"):
        post_json(OPENROUTER_URL, {}, b"{}", 5, clock=clock)

    [connection] = made
    assert (connection.reads, clock.now, connection.closed) == (5, 1005.0, True)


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
