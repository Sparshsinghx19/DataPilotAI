"""OpenAI-compatible chat-completions providers (Ollama, vLLM, LM Studio, Gemini, hosted APIs).

Only this module talks to the LLM over HTTP; services depend on the ``LLMProvider`` protocol.
Logs carry model, status, latency, token counts and retry attempts only: never prompts,
responses, headers or credentials. Error messages never include upstream response bodies.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx2
from pydantic import SecretStr

from app.core.config import Settings
from app.knowledge.types import ChatRequest, ChatResult, LLMError

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = frozenset({502, 503, 504})
HEALTH_CHECK_TIMEOUT_SECONDS = 5.0
BACKOFF_BASE_SECONDS = 0.5
# Gemini ``reasoning_effort`` used when a request turns thinking off.
GEMINI_THINKING_OFF = "minimal"  # accepted by 2.5 and 3.x; "none" is refused by 3.x lite
# Indirection so tests can replace the backoff sleep without touching the global asyncio.
_sleep = asyncio.sleep


def _optional_int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


class OpenAICompatibleProvider:
    """``LLMProvider`` over ``POST {base_url}/chat/completions`` (non-streaming)."""

    retryable_status: frozenset[int] = RETRYABLE_STATUS

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: SecretStr | None,
        timeout_seconds: float,
        max_retries: int,
        client: httpx2.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._model = model
        self._api_key = api_key
        self._timeout_seconds = timeout_seconds
        self._max_retries = max(0, max_retries)
        self._owns_client = client is None
        self._client = client or httpx2.AsyncClient(
            timeout=httpx2.Timeout(timeout_seconds), follow_redirects=False
        )

    @property
    def model(self) -> str:
        return self._model

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self._api_key is not None:
            headers["Authorization"] = f"Bearer {self._api_key.get_secret_value()}"
        return headers

    def _payload(self, request: ChatRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "temperature": request.temperature,
            "max_tokens": request.max_tokens,
            "stream": False,
        }
        if request.response_format is not None:
            payload["response_format"] = request.response_format
        return payload

    def _endpoint(self) -> str:
        return f"{self._base_url}/chat/completions"

    async def complete(self, request: ChatRequest) -> ChatResult:
        payload = self._payload(request)
        url = self._endpoint()
        attempts = self._max_retries + 1
        start = time.perf_counter()
        response: httpx2.Response | None = None

        for attempt in range(1, attempts + 1):
            retryable_code: str | None = None
            try:
                response = await self._client.post(
                    url,
                    json=payload,
                    headers=self._headers(),
                    timeout=httpx2.Timeout(self._timeout_seconds),
                    follow_redirects=False,
                )
            except httpx2.ConnectTimeout:
                retryable_code = "llm_timeout"
            except httpx2.TimeoutException as exc:
                self._log_failure("timeout", None, start, attempt)
                raise LLMError("llm_timeout", "The language model timed out.") from exc
            except httpx2.ConnectError:
                retryable_code = "llm_unavailable"
            except httpx2.HTTPError as exc:
                self._log_failure("transport_error", None, start, attempt)
                raise LLMError("llm_unavailable", "The language model is unavailable.") from exc
            else:
                if response.status_code in self.retryable_status:
                    retryable_code = "llm_unavailable"

            if retryable_code is None:
                break
            if attempt >= attempts:
                status = response.status_code if response is not None else None
                self._log_failure("retries_exhausted", status, start, attempt)
                message = (
                    "The language model timed out."
                    if retryable_code == "llm_timeout"
                    else "The language model is unavailable."
                )
                raise LLMError(retryable_code, message)
            response = None
            logger.warning(
                "knowledge.llm.retry",
                extra={"model": self._model, "attempt": attempt, "max_attempts": attempts},
            )
            await _sleep(BACKOFF_BASE_SECONDS * (2 ** (attempt - 1)))

        if response is None:  # pragma: no cover - loop always sets or raises
            raise LLMError("llm_unavailable", "The language model is unavailable.")

        status = response.status_code
        if status == 429:
            self._log_failure("rate_limited", status, start, attempt)
            raise LLMError("llm_rate_limited", "The language model is rate limited.")
        if status in (401, 403):
            self._log_failure("auth_failed", status, start, attempt)
            raise LLMError("llm_auth_failed", "The language model rejected the credentials.")
        if not 200 <= status < 300:  # includes 3xx: redirects are never followed
            self._log_failure("http_error", status, start, attempt)
            raise LLMError("llm_unavailable", "The language model is unavailable.")

        result = self._parse(response, start)
        logger.info(
            "knowledge.llm.completed",
            extra={
                "model": self._model,
                "status_code": status,
                "latency_ms": result.latency_ms,
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "finish_reason": result.finish_reason,
                "attempts": attempt,
            },
        )
        return result

    def _parse(self, response: httpx2.Response, start: float) -> ChatResult:
        invalid = LLMError("llm_invalid_response", "The language model returned an invalid reply.")
        try:
            data: Any = response.json()
        except ValueError as exc:
            self._log_failure("invalid_json", response.status_code, start, None)
            raise invalid from exc
        try:
            choice = data["choices"][0]
            content = choice["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            self._log_failure("missing_content", response.status_code, start, None)
            raise invalid from exc
        if not isinstance(content, str) or not content.strip():
            self._log_failure("empty_content", response.status_code, start, None)
            raise invalid

        usage = data.get("usage") if isinstance(data, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
        model = data.get("model")
        return ChatResult(
            content=content.strip(),
            model=model if isinstance(model, str) and model else self._model,
            latency_ms=round((time.perf_counter() - start) * 1000, 3),
            prompt_tokens=_optional_int(usage.get("prompt_tokens")),
            completion_tokens=_optional_int(usage.get("completion_tokens")),
            finish_reason=finish_reason if isinstance(finish_reason, str) else None,
        )

    def _log_failure(
        self, reason: str, status_code: int | None, start: float, attempts: int | None
    ) -> None:
        logger.warning(
            "knowledge.llm.failed",
            extra={
                "model": self._model,
                "reason": reason,
                "status_code": status_code,
                "latency_ms": round((time.perf_counter() - start) * 1000, 3),
                "attempts": attempts,
            },
        )

    async def health_check(self) -> None:
        timeout = min(HEALTH_CHECK_TIMEOUT_SECONDS, self._timeout_seconds)
        try:
            response = await self._client.get(
                f"{self._base_url}/models",
                headers=self._headers(),
                timeout=httpx2.Timeout(timeout),
                follow_redirects=False,
            )
        except httpx2.HTTPError as exc:
            logger.warning("knowledge.llm.health_failed", extra={"model": self._model})
            raise LLMError("llm_unavailable", "The language model is unavailable.") from exc
        if response.status_code >= 400:
            logger.warning(
                "knowledge.llm.health_failed",
                extra={"model": self._model, "status_code": response.status_code},
            )
            raise LLMError("llm_unavailable", "The language model is unavailable.")


class OllamaProvider(OpenAICompatibleProvider):
    """``LLMProvider`` over Ollama's native ``POST {base_url}/api/chat``.

    Used instead of the OpenAI-compatible endpoint because only the native API exposes
    grammar-constrained output from a JSON schema (``format``), an explicit thinking switch
    (``think``) and the context window (``num_ctx``). Transport, retries and logging are inherited.
    The response is still validated by the caller; constrained decoding cannot express
    cross-field rules.
    """

    provider_name = "ollama"
    # Ollama answers 500 when its llama.cpp runner crashes (observed intermittently with
    # qwen3.5 on 0.40.19: std::bad_alloc); it restarts the runner, so one bounded retry helps.
    retryable_status = frozenset({500, 502, 503, 504})

    def __init__(self, *, context_tokens: int, think: bool | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._context_tokens = context_tokens
        self._default_think = think

    def _endpoint(self) -> str:
        return f"{self._base_url}/api/chat"

    def _payload(self, request: ChatRequest) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "stream": False,
            "options": {
                "temperature": request.temperature,
                "num_predict": request.max_tokens,
                "num_ctx": self._context_tokens,
            },
        }
        fmt = request.response_format or {}
        if fmt.get("type") == "json_schema":
            schema = (fmt.get("json_schema") or {}).get("schema")
            if isinstance(schema, dict):
                payload["format"] = schema
        elif fmt.get("type") == "json_object":
            payload["format"] = "json"
        think = request.think if request.think is not None else self._default_think
        if think is not None:
            payload["think"] = think
        return payload

    def _parse(self, response: httpx2.Response, start: float) -> ChatResult:
        invalid = LLMError("llm_invalid_response", "The language model returned an invalid reply.")
        try:
            data: Any = response.json()
            message = data["message"]
            content = message.get("content") or ""
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            self._log_failure("invalid_json", response.status_code, start, None)
            raise invalid from exc
        if data.get("done") is False:
            # A 200 with an unfinished, empty body: the runner died mid-request.
            self._log_failure("incomplete", response.status_code, start, None)
            raise LLMError("llm_unavailable", "The language model is unavailable.")
        done_reason = data.get("done_reason")
        finish = done_reason if isinstance(done_reason, str) else None
        if not isinstance(content, str) or (not content.strip() and finish != "length"):
            self._log_failure("empty_content", response.status_code, start, None)
            raise invalid
        thinking = message.get("thinking")
        model = data.get("model")
        return ChatResult(
            content=content.strip(),
            model=model if isinstance(model, str) and model else self._model,
            latency_ms=round((time.perf_counter() - start) * 1000, 3),
            prompt_tokens=_optional_int(data.get("prompt_eval_count")),
            completion_tokens=_optional_int(data.get("eval_count")),
            # "length": the output budget ran out; callers must not treat it as complete.
            finish_reason=finish,
            thinking_chars=len(thinking) if isinstance(thinking, str) else 0,
        )

    async def complete(self, request: ChatRequest) -> ChatResult:
        for attempt in range(self._max_retries + 1):
            try:
                return await super().complete(request)
            except LLMError as exc:
                # Only the "runner died mid-request" case reaches here retryable; HTTP-level
                # retries already happened inside the base implementation.
                if exc.code != "llm_unavailable" or attempt >= self._max_retries:
                    raise
                await _sleep(BACKOFF_BASE_SECONDS * (2**attempt))
        raise LLMError("llm_unavailable", "The language model is unavailable.")  # pragma: no cover

    async def health_check(self) -> None:
        timeout = min(HEALTH_CHECK_TIMEOUT_SECONDS, self._timeout_seconds)
        try:
            response = await self._client.get(
                f"{self._base_url}/api/tags", timeout=httpx2.Timeout(timeout)
            )
        except httpx2.HTTPError as exc:
            raise LLMError("llm_unavailable", "The language model is unavailable.") from exc
        if response.status_code >= 400:
            raise LLMError("llm_unavailable", "The language model is unavailable.")


class GeminiProvider(OpenAICompatibleProvider):
    """``LLMProvider`` over Google Gemini's OpenAI-compatible endpoint
    (``{base_url}/chat/completions``, base URL
    ``https://generativelanguage.googleapis.com/v1beta/openai``; Bearer API key).

    Differences from the generic client: the thinking switch maps to ``reasoning_effort`` (Gemini
    models think by default, and thinking tokens count against ``max_tokens``), and HTTP 500 is
    retried once because Google documents it as transient. Gemini is always a third-party
    service: what may be sent to it is decided by the callers (``ai_consent``), not here.
    """

    provider_name = "gemini"
    retryable_status = frozenset({500, 502, 503, 504})

    def __init__(self, *, think: bool | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._default_think = think

    def _payload(self, request: ChatRequest) -> dict[str, Any]:
        payload = super()._payload(request)
        fmt = payload.get("response_format")
        if isinstance(fmt, dict) and fmt.get("type") == "json_schema":
            inner = fmt.get("json_schema") or {}
            if isinstance(inner.get("schema"), dict):
                payload["response_format"] = {
                    **fmt,
                    "json_schema": {**inner, "schema": gemini_schema(inner["schema"])},
                }
        think = request.think if request.think is not None else self._default_think
        if think is not None:
            payload["reasoning_effort"] = "low" if think else GEMINI_THINKING_OFF
        return payload


def gemini_schema(node: Any) -> Any:
    """Rewrite a JSON schema into the subset Gemini's structured output honours.

    Gemini ignores ``patternProperties``, so a map such as ``casts`` or ``mapping`` comes back
    as ``{}``. Each one becomes ``additionalProperties`` with the same value schema (several
    patterns: ``anyOf`` of their value schemas). Only the decoding grammar is loosened: the
    reply is still validated with the full Pydantic model, key patterns included.
    """
    if isinstance(node, list):
        return [gemini_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {key: gemini_schema(value) for key, value in node.items()}
    patterns = out.pop("patternProperties", None)
    if isinstance(patterns, dict) and patterns and "additionalProperties" not in node:
        values = list(patterns.values())
        out["additionalProperties"] = values[0] if len(values) == 1 else {"anyOf": values}
    elif isinstance(patterns, dict) and patterns:
        out["patternProperties"] = patterns  # explicit additionalProperties wins: keep as is
    return out


def create_llm_provider(settings: Settings) -> OpenAICompatibleProvider | None:
    """Build the configured provider, or None when no LLM is configured."""
    if settings.llm_base_url is None:
        return None
    if settings.llm_provider == "ollama":
        return OllamaProvider(
            base_url=settings.llm_base_url,
            model=settings.llm_model,
            api_key=settings.llm_api_key,
            timeout_seconds=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
            context_tokens=settings.llm_context_tokens,
            think=settings.llm_think,
        )
    if settings.llm_provider == "gemini":
        return GeminiProvider(
            base_url=settings.llm_base_url,
            model=settings.llm_model,
            api_key=settings.llm_api_key,
            timeout_seconds=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
            think=settings.llm_think,
        )
    return OpenAICompatibleProvider(
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        api_key=settings.llm_api_key,
        timeout_seconds=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )
