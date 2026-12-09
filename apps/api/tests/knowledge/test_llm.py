"""Tests for the OpenAI-compatible LLM provider using httpx2.MockTransport (no network)."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from app.knowledge import llm as llm_module
from app.knowledge.llm import (
    GeminiProvider,
    OllamaProvider,
    OpenAICompatibleProvider,
    create_llm_provider,
    gemini_schema,
)
from app.knowledge.types import ChatMessage, ChatRequest, LLMError
from app.services.usage import provider_name
from tests.conftest import make_settings

BASE = "http://llm.test/v1"
PROMPT_SECRET = "PROMPT-SENTINEL-7731"
REQUEST = ChatRequest(
    messages=[
        ChatMessage(role="system", content="system rules"),
        ChatMessage(role="user", content=f"question {PROMPT_SECRET}"),
    ],
    temperature=0.1,
    max_tokens=64,
)

Handler = Callable[[httpx2.Request], httpx2.Response]


def ok_body(content: str = "Answer [S1]", **extra: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": "echo-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 12, "completion_tokens": 3},
    }
    body.update(extra)
    return body


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    delays: list[float] = []

    async def fake_sleep(delay: float) -> None:
        delays.append(delay)

    monkeypatch.setattr(llm_module, "_sleep", fake_sleep)
    return delays


def make_provider(
    handler: Handler, *, api_key: str | None = None, max_retries: int = 1
) -> OpenAICompatibleProvider:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return OpenAICompatibleProvider(
        base_url=BASE + "/",
        model="test-model",
        api_key=SecretStr(api_key) if api_key else None,
        timeout_seconds=10,
        max_retries=max_retries,
        client=client,
    )


def run(provider: OpenAICompatibleProvider, coro_factory: Callable[[], Any]) -> Any:
    async def main() -> Any:
        try:
            return await coro_factory()
        finally:
            await provider.aclose()

    return asyncio.run(main())


def complete(provider: OpenAICompatibleProvider) -> Any:
    return run(provider, lambda: provider.complete(REQUEST))


def test_success_parses_response_and_payload() -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=ok_body("  Answer [S1]  "))

    provider = make_provider(handler)
    result = complete(provider)
    assert result.content == "Answer [S1]"
    assert result.model == "echo-model"
    assert (result.prompt_tokens, result.completion_tokens) == (12, 3)
    assert result.finish_reason == "stop"
    assert result.latency_ms >= 0
    assert provider.model == "test-model"

    (request,) = seen
    assert request.method == "POST"
    assert str(request.url) == f"{BASE}/chat/completions"
    payload = json.loads(request.content)
    assert payload == {
        "model": "test-model",
        "messages": [
            {"role": "system", "content": "system rules"},
            {"role": "user", "content": f"question {PROMPT_SECRET}"},
        ],
        "temperature": 0.1,
        "max_tokens": 64,
        "stream": False,
    }


def test_missing_usage_is_tolerated() -> None:
    body = ok_body()
    del body["usage"]
    del body["model"]
    provider = make_provider(lambda r: httpx2.Response(200, json=body))
    result = complete(provider)
    assert result.prompt_tokens is None
    assert result.completion_tokens is None
    assert result.model == "test-model"


def test_authorization_header_only_when_key_set() -> None:
    headers: list[str | None] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        headers.append(request.headers.get("authorization"))
        return httpx2.Response(200, json=ok_body())

    complete(make_provider(handler, api_key="sk-test-123"))
    complete(make_provider(handler))
    assert headers == ["Bearer sk-test-123", None]


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (429, "llm_rate_limited"),
        (401, "llm_auth_failed"),
        (403, "llm_auth_failed"),
        (400, "llm_unavailable"),
        (404, "llm_unavailable"),
        (500, "llm_unavailable"),
    ],
)
def test_error_statuses_map_without_retry(status: int, code: str) -> None:
    calls: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(1)
        return httpx2.Response(status, text=f"upstream body {PROMPT_SECRET}")

    with pytest.raises(LLMError) as info:
        complete(make_provider(handler, max_retries=3))
    assert info.value.code == code
    assert len(calls) == 1
    assert PROMPT_SECRET not in str(info.value)
    assert "upstream body" not in str(info.value)


def test_503_retried_then_success(no_sleep: list[float]) -> None:
    responses = [httpx2.Response(503), httpx2.Response(502), httpx2.Response(200, json=ok_body())]

    def handler(request: httpx2.Request) -> httpx2.Response:
        return responses.pop(0)

    result = complete(make_provider(handler, max_retries=2))
    assert result.content == "Answer [S1]"
    assert no_sleep == [0.5, 1.0]


def test_503_exhausted() -> None:
    calls: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(1)
        return httpx2.Response(503)

    with pytest.raises(LLMError) as info:
        complete(make_provider(handler, max_retries=1))
    assert info.value.code == "llm_unavailable"
    assert len(calls) == 2


def test_connect_error_retried_then_unavailable() -> None:
    calls: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(1)
        raise httpx2.ConnectError("refused", request=request)

    with pytest.raises(LLMError) as info:
        complete(make_provider(handler, max_retries=2))
    assert info.value.code == "llm_unavailable"
    assert len(calls) == 3


def test_connect_error_then_success() -> None:
    state = {"n": 0}

    def handler(request: httpx2.Request) -> httpx2.Response:
        state["n"] += 1
        if state["n"] == 1:
            raise httpx2.ConnectError("refused", request=request)
        return httpx2.Response(200, json=ok_body())

    assert complete(make_provider(handler)).content == "Answer [S1]"


def test_read_timeout_not_retried() -> None:
    calls: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(1)
        raise httpx2.ReadTimeout("slow", request=request)

    with pytest.raises(LLMError) as info:
        complete(make_provider(handler, max_retries=3))
    assert info.value.code == "llm_timeout"
    assert len(calls) == 1


def test_connect_timeout_retried_then_timeout() -> None:
    calls: list[int] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        calls.append(1)
        raise httpx2.ConnectTimeout("slow connect", request=request)

    with pytest.raises(LLMError) as info:
        complete(make_provider(handler, max_retries=1))
    assert info.value.code == "llm_timeout"
    assert len(calls) == 2


@pytest.mark.parametrize(
    "response",
    [
        httpx2.Response(200, text="not json"),
        httpx2.Response(200, json={"choices": []}),
        httpx2.Response(200, json={"choices": [{"message": {}}]}),
        httpx2.Response(200, json={"choices": [{"message": {"content": None}}]}),
        httpx2.Response(200, json={"choices": [{"message": {"content": "   "}}]}),
        httpx2.Response(200, json=["unexpected"]),
    ],
)
def test_invalid_responses(response: httpx2.Response) -> None:
    with pytest.raises(LLMError) as info:
        complete(make_provider(lambda r: response))
    assert info.value.code == "llm_invalid_response"


def test_redirects_not_followed() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(302, headers={"location": "http://evil.test/steal"})

    with pytest.raises(LLMError) as info:
        complete(make_provider(handler))
    assert info.value.code == "llm_unavailable"


def test_health_check_success_and_failure() -> None:
    seen: list[str] = []

    def healthy(request: httpx2.Request) -> httpx2.Response:
        seen.append(f"{request.method} {request.url}")
        return httpx2.Response(200, json={"data": []})

    provider = make_provider(healthy)
    run(provider, provider.health_check)
    assert seen == [f"GET {BASE}/models"]

    failing = make_provider(lambda r: httpx2.Response(500))
    with pytest.raises(LLMError) as info:
        run(failing, failing.health_check)
    assert info.value.code == "llm_unavailable"

    def refused(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    down = make_provider(refused)
    with pytest.raises(LLMError) as info2:
        run(down, down.health_check)
    assert info2.value.code == "llm_unavailable"


def test_logs_never_contain_prompt_response_or_key(caplog: pytest.LogCaptureFixture) -> None:
    responses = [
        httpx2.Response(503),
        httpx2.Response(200, json=ok_body(f"reply {PROMPT_SECRET}-RESP")),
    ]
    with caplog.at_level(logging.DEBUG):
        complete(make_provider(lambda r: responses.pop(0), api_key="sk-very-secret"))
        with pytest.raises(LLMError):
            complete(make_provider(lambda r: httpx2.Response(401, text=PROMPT_SECRET)))
    llm_records = [r for r in caplog.records if r.name == "app.knowledge.llm"]
    assert llm_records
    dumped = " ".join(f"{r.getMessage()} {r.__dict__}" for r in caplog.records)
    assert PROMPT_SECRET not in dumped
    assert "sk-very-secret" not in dumped
    assert "system rules" not in dumped


def test_owned_client_is_closed() -> None:
    provider = OpenAICompatibleProvider(
        base_url=BASE, model="m", api_key=None, timeout_seconds=5, max_retries=0
    )
    asyncio.run(provider.aclose())
    assert provider._client.is_closed


def test_create_llm_provider() -> None:
    assert create_llm_provider(make_settings(llm_base_url=None)) is None
    provider = create_llm_provider(
        make_settings(llm_base_url="http://localhost:11434/v1", llm_model="qwen")
    )
    assert isinstance(provider, OpenAICompatibleProvider)
    assert provider.model == "qwen"
    asyncio.run(provider.aclose())


# ---------------------------------------------------------------------------- native Ollama


def make_ollama(handler: Handler) -> OllamaProvider:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return OllamaProvider(
        base_url="http://ollama.test",
        model="qwen3.5:4b",
        api_key=None,
        timeout_seconds=10,
        max_retries=0,
        context_tokens=8192,
        client=client,
    )


def test_ollama_native_payload_and_parse() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        assert request.url.path == "/api/chat"
        seen.append(json.loads(request.content))
        return httpx2.Response(
            200,
            json={
                "model": "qwen3.5:4b",
                "message": {"role": "assistant", "content": ' {"ok": true} ', "thinking": "hmm"},
                "done_reason": "stop",
                "prompt_eval_count": 1200,
                "eval_count": 300,
            },
        )

    provider = make_ollama(handler)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    request = ChatRequest(
        messages=[ChatMessage(role="user", content="hi")],
        temperature=0.0,
        max_tokens=2048,
        response_format={"type": "json_schema", "json_schema": {"name": "x", "schema": schema}},
        think=False,
    )
    result = run(provider, lambda: provider.complete(request))
    [payload] = seen
    assert payload["format"] == schema
    assert payload["think"] is False
    assert payload["stream"] is False
    assert payload["options"] == {"temperature": 0.0, "num_predict": 2048, "num_ctx": 8192}
    assert result.content == '{"ok": true}'
    assert (result.prompt_tokens, result.completion_tokens) == (1200, 300)
    assert result.finish_reason == "stop"
    assert result.thinking_chars == 3
    assert provider_name(provider) == "ollama"


def test_ollama_truncation_is_reported_not_hidden() -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        body = json.loads(request.content)
        assert "think" not in body  # unset: model default
        assert body["format"] == "json"
        return httpx2.Response(
            200,
            json={"message": {"content": ""}, "done_reason": "length", "eval_count": 2048},
        )

    provider = make_ollama(handler)
    request = ChatRequest(
        messages=[ChatMessage(role="user", content="hi")],
        temperature=0.0,
        max_tokens=2048,
        response_format={"type": "json_object"},
    )
    result = run(provider, lambda: provider.complete(request))
    assert result.finish_reason == "length"
    assert result.content == ""


def test_ollama_empty_reply_without_truncation_is_invalid() -> None:
    provider = make_ollama(
        lambda _: httpx2.Response(200, json={"message": {"content": " "}, "done_reason": "stop"})
    )
    with pytest.raises(LLMError) as excinfo:
        complete(provider)
    assert excinfo.value.code == "llm_invalid_response"


def test_factory_selects_provider() -> None:
    ollama = create_llm_provider(
        make_settings(llm_base_url="http://127.0.0.1:11434", llm_provider="ollama")
    )
    assert isinstance(ollama, OllamaProvider)
    generic = create_llm_provider(make_settings(llm_base_url="http://x/v1"))
    assert type(generic) is OpenAICompatibleProvider


def test_ollama_runner_crash_is_retried_once(no_sleep: list[float]) -> None:
    replies = iter(
        [
            httpx2.Response(500, json={"error": "llama-server process has terminated"}),
            httpx2.Response(200, json={"model": "", "message": {"content": ""}, "done": False}),
            httpx2.Response(200, json={"message": {"content": "{}"}, "done": True}),
        ]
    )
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(lambda _: next(replies)))
    provider = OllamaProvider(
        base_url="http://ollama.test",
        model="qwen3.5:4b",
        api_key=None,
        timeout_seconds=10,
        max_retries=1,
        context_tokens=8192,
        client=client,
    )
    result = complete(provider)
    assert result.content == "{}"


def test_ollama_runner_crash_without_retries_fails_cleanly() -> None:
    provider = make_ollama(lambda _: httpx2.Response(500, json={"error": "bad_alloc"}))
    with pytest.raises(LLMError) as excinfo:
        complete(provider)
    assert excinfo.value.code == "llm_unavailable"


# ---------------------------------------------------------------------------- Gemini


GEMINI_BASE = "https://gemini.test/v1beta/openai"


def make_gemini(handler: Handler, *, think: bool | None = None) -> GeminiProvider:
    client = httpx2.AsyncClient(transport=httpx2.MockTransport(handler))
    return GeminiProvider(
        base_url=GEMINI_BASE,
        model="gemini-test",
        api_key=SecretStr("gemini-secret-key"),
        timeout_seconds=10,
        max_retries=1,
        think=think,
        client=client,
    )


@pytest.mark.parametrize(
    ("default", "per_request", "expected"),
    [
        (None, None, None),
        (None, False, "minimal"),
        (None, True, "low"),
        (False, None, "minimal"),
        (True, False, "minimal"),
    ],
)
def test_gemini_payload_maps_thinking_to_reasoning_effort(
    default: bool | None, per_request: bool | None, expected: str | None
) -> None:
    seen: list[httpx2.Request] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=ok_body('{"ok": true}'))

    provider = make_gemini(handler, think=default)
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    fmt = {"type": "json_schema", "json_schema": {"name": "x", "schema": schema}}
    request = ChatRequest(
        messages=[ChatMessage(role="user", content="hi")],
        temperature=0.0,
        max_tokens=2048,
        response_format=fmt,
        think=per_request,
    )
    result = run(provider, lambda: provider.complete(request))
    [sent] = seen
    assert sent.url.path == "/v1beta/openai/chat/completions"
    assert sent.headers["authorization"] == "Bearer gemini-secret-key"
    payload = json.loads(sent.content)
    assert payload.get("reasoning_effort") == expected
    assert payload["response_format"] == fmt
    assert payload["max_tokens"] == 2048
    assert result.content == '{"ok": true}'
    assert provider_name(provider) == "gemini"


def test_gemini_internal_error_is_retried_once(no_sleep: list[float]) -> None:
    statuses = iter([500, 200])

    def handler(request: httpx2.Request) -> httpx2.Response:
        status = next(statuses)
        return httpx2.Response(status, json=ok_body() if status == 200 else {"error": "x"})

    provider = make_gemini(handler)
    assert run(provider, lambda: provider.complete(REQUEST)).content == "Answer [S1]"
    assert no_sleep == [0.5]


def test_gemini_rejected_key_never_leaks(caplog: pytest.LogCaptureFixture) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(401, json={"error": {"message": "API key gemini-secret-key bad"}})

    provider = make_gemini(handler)
    with caplog.at_level(logging.DEBUG), pytest.raises(LLMError) as info:
        run(provider, lambda: provider.complete(REQUEST))
    assert info.value.code == "llm_auth_failed"
    assert "gemini-secret-key" not in str(info.value)
    assert "gemini-secret-key" not in caplog.text
    assert PROMPT_SECRET not in caplog.text


def test_create_gemini_provider_requires_external() -> None:
    provider = create_llm_provider(
        make_settings(
            llm_base_url=GEMINI_BASE,
            llm_provider="gemini",
            llm_external=True,
            llm_model="gemini-test",
            llm_think=False,
        )
    )
    assert isinstance(provider, GeminiProvider)
    asyncio.run(provider.aclose())
    with pytest.raises(ValueError, match="LLM_EXTERNAL=true"):
        make_settings(llm_base_url=GEMINI_BASE, llm_provider="gemini", llm_external=False)


def test_gemini_schema_turns_pattern_maps_into_additional_properties() -> None:
    value = {"type": "string", "enum": ["date", "integer"]}
    schema = {
        "type": "object",
        "properties": {
            "casts": {"type": "object", "minProperties": 1, "patternProperties": {"^a$": value}},
            "multi": {
                "type": "object",
                "patternProperties": {"^a$": value, "^b$": {"type": "integer"}},
            },
            "explicit": {
                "type": "object",
                "additionalProperties": False,
                "patternProperties": {"^a$": value},
            },
        },
        "$defs": {"Inner": {"type": "object", "patternProperties": {"^x$": {"type": "string"}}}},
    }
    out = gemini_schema(schema)
    casts = out["properties"]["casts"]
    assert casts == {"type": "object", "minProperties": 1, "additionalProperties": value}
    assert out["properties"]["multi"]["additionalProperties"] == {
        "anyOf": [value, {"type": "integer"}]
    }
    assert "patternProperties" in out["properties"]["explicit"]
    assert out["$defs"]["Inner"]["additionalProperties"] == {"type": "string"}
    assert "patternProperties" in schema["properties"]["casts"]  # input not mutated


def test_gemini_payload_uses_gemini_schema_dialect() -> None:
    from app.pipelines.prompts import response_format

    seen: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen.append(json.loads(request.content))
        return httpx2.Response(200, json=ok_body("{}"))

    provider = make_gemini(handler)
    request = ChatRequest(
        messages=[ChatMessage(role="user", content="plan")],
        temperature=0.0,
        max_tokens=256,
        response_format=response_format("json_schema"),
    )
    run(provider, lambda: provider.complete(request))
    sent = json.dumps(seen[0]["response_format"])
    assert "patternProperties" not in sent
    assert seen[0]["response_format"]["json_schema"]["name"] == "pipeline_plan"
