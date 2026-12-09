"""Chat completions with structured output, through the LLM gateway (ADR-0006).

* ``GatewayChat`` - OpenAI-compatible ``/v1/chat/completions`` of LiteLLM with
  ``response_format = json_schema`` (structured output: no re-parsing loops, R7).
* ``FakeChat`` - deterministic provider for CI and local runs: replays recorded
  responses (cassettes, keyed by a hash of model + messages) and otherwise asks a
  ``responder`` function keyed by the prompt id. No network, no keys (CLAUDE.md rule 7).

Every call emits an OTel span with GenAI semantic-convention attributes and returns
``Usage`` (tokens, cost from the catalogue) for the thesis cost metrics.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, TypeVar

import httpx
from opentelemetry import trace
from pydantic import BaseModel, ValidationError

from bomagent_bom.model import Usage
from bomagent_common.metrics import record_llm_call_duration
from bomagent_llm.catalog import Catalog, ModelSpec

tracer = trace.get_tracer(__name__)
T = TypeVar("T", bound=BaseModel)


#: how the usage of a failed call was obtained
#: ``metered`` - reported by the provider; ``estimated`` - the provider bills the call but
#: reported nothing (timeout: prompt tokens estimated from its length, output unknown, so a
#: lower bound); ``unbilled`` - recorded as an explicit 0 (rejected or never delivered)
Billing = Literal["metered", "estimated", "unbilled"]


class LlmError(RuntimeError):
    """Gateway failure or a response that does not match the requested schema.

    ``usage`` carries what the failed attempts still cost (thesis cost metric) and
    ``billing`` how that figure was obtained."""

    def __init__(
        self, message: str, usage: Usage | None = None, *, billing: Billing = "metered"
    ) -> None:
        super().__init__(message)
        self.usage = usage or Usage()
        self.billing: Billing = billing


class _UnreachableError(LlmError):
    """No request reached the provider (transport failure after the retries)."""


class CassetteMissError(LookupError):
    """Replay-only mode found no recorded response for a request. Not an ``LlmError``: a
    broken replay is a setup error, never a model failure to be scored."""


@dataclass(frozen=True)
class Message:
    role: str  # system | user | assistant
    content: str


DEFAULT_TEMPERATURE = 0.0


@dataclass
class ChatRequest:
    prompt_id: str
    prompt_version: str
    model: ModelSpec
    messages: list[Message]
    schema_name: str
    json_schema: dict[str, Any]
    temperature: float = DEFAULT_TEMPERATURE
    max_tokens: int = 4096
    metadata: dict[str, str] = field(default_factory=dict)

    def cache_key(self) -> str:
        body = json.dumps(
            {
                "model": self.model.gateway_model,
                "messages": [[m.role, m.content] for m in self.messages],
                "schema": self.schema_name,
                "schema_body": self.json_schema,
                "temperature": self.temperature,
                "max_tokens": self.max_tokens,
            },
            sort_keys=True,
        )
        return hashlib.sha256(body.encode()).hexdigest()


@dataclass
class ChatResult:
    data: dict[str, Any]
    usage: Usage
    model_id: str
    raw: str = ""


class ChatClient(Protocol):
    async def complete(self, request: ChatRequest) -> ChatResult: ...


async def structured[T: BaseModel](
    client: ChatClient, request: ChatRequest, schema: type[T]
) -> tuple[T, Usage]:
    """Run ``request`` and validate the JSON against ``schema`` (one retry on mismatch)."""
    total = Usage()
    for attempt in range(2):
        try:
            result = await client.complete(request)
        except LlmError as exc:
            raise LlmError(str(exc), total + exc.usage, billing=exc.billing) from exc
        total = total + result.usage
        try:
            return schema.model_validate(result.data), total
        except ValidationError as exc:
            if attempt == 1:
                raise LlmError(
                    f"{request.prompt_id}: response does not match schema", total
                ) from exc
    raise AssertionError("unreachable")  # pragma: no cover


def _span_attrs(request: ChatRequest) -> dict[str, Any]:
    return {
        "gen_ai.operation.name": "chat",
        "gen_ai.system": request.model.provider,
        "gen_ai.request.model": request.model.gateway_model,
        "gen_ai.request.temperature": request.temperature,
        "gen_ai.request.max_tokens": request.max_tokens,
        "bomagent.prompt.id": request.prompt_id,
        "bomagent.prompt.version": request.prompt_version,
        "bomagent.model.license_class": request.model.license_class.value,
    }


def _usage(
    spec: ModelSpec, prompt_tokens: int, completion_tokens: int, seconds: float, cached: int = 0
) -> Usage:
    return Usage(
        llm_calls=1,
        input_tokens=prompt_tokens,
        output_tokens=completion_tokens,
        cached_input_tokens=cached,
        cost_eur=spec.cost(prompt_tokens, completion_tokens),
        wall_time_s=seconds,
    )


#: transient failures worth another attempt. Not 408: the gateway's timeout means the
#: generation itself ran out of time, and repeating it repeats the same long, paid call.
RETRY_STATUS = frozenset({409, 429, 500, 502, 503, 504})

#: per-call time budget. Structured outputs of the long steps (extract/validate/compose:
#: thousands of tokens) take minutes on large models - Mistral Large measured in the pilot
#: at a few dozen output tokens/s - so a fixed 120 s cut them off. The budget assumes a
#: slow sustained rate and is capped; the gateway's ``request_timeout`` must not be lower.
CALL_TIMEOUT_BASE_S = 60.0
CALL_TIMEOUT_MIN_TOKENS_PER_S = 15.0
CALL_TIMEOUT_MAX_S = 900.0
#: the client waits this much longer than the gateway, so the gateway's own timeout
#: answer arrives first (a clean 408 instead of a dropped connection)
CLIENT_TIMEOUT_MARGIN_S = 15.0
CONNECT_TIMEOUT_S = 10.0


def call_timeout_s(max_tokens: int) -> float:
    """Wall-clock budget of one chat call that may produce up to ``max_tokens`` tokens."""
    budget = CALL_TIMEOUT_BASE_S + max_tokens / CALL_TIMEOUT_MIN_TOKENS_PER_S
    return float(min(CALL_TIMEOUT_MAX_S, round(budget)))


class GatewayChat:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        client: httpx.AsyncClient | None = None,
        max_retries: int = 2,
        backoff_s: float = 1.0,
    ) -> None:
        self._max_retries = max_retries
        self._backoff = backoff_s
        self._headers = {"Authorization": f"Bearer {api_key}"}
        # the read timeout is set per call (``call_timeout_s``), see ``complete``
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=httpx.Timeout(CALL_TIMEOUT_MAX_S)
        )

    async def _post_with_retry(
        self, body: dict[str, Any], span: Any, limits: httpx.Timeout
    ) -> httpx.Response:
        """Retry transient failures (rate limits, 5xx, transport) with exponential backoff,
        honouring ``Retry-After``. A call that ran out of time is not repeated."""
        attempt = 0
        while True:
            retry_after = 0.0
            try:
                resp = await self._client.post(
                    "/v1/chat/completions", json=body, headers=self._headers, timeout=limits
                )
            except (httpx.ReadTimeout, httpx.WriteTimeout) as exc:
                span.set_status(trace.StatusCode.ERROR, type(exc).__name__)
                raise LlmError(
                    f"gateway timed out after {limits.read:.0f}s", billing="estimated"
                ) from exc
            except httpx.HTTPError as exc:
                if attempt >= self._max_retries:
                    span.set_status(trace.StatusCode.ERROR, type(exc).__name__)
                    raise _UnreachableError(
                        f"gateway unreachable: {type(exc).__name__}", billing="unbilled"
                    ) from exc
            else:
                if resp.status_code not in RETRY_STATUS or attempt >= self._max_retries:
                    return resp
                with contextlib.suppress(ValueError):
                    retry_after = float(resp.headers.get("retry-after", "0"))
            attempt += 1
            span.add_event("retry", {"attempt": attempt})
            await asyncio.sleep(min(max(self._backoff * 2 ** (attempt - 1), retry_after), 30.0))

    async def complete(self, request: ChatRequest) -> ChatResult:
        # a reasoning model's thinking counts against max_tokens: reserve room for it
        max_tokens = request.max_tokens + request.model.reasoning_tokens
        budget_s = call_timeout_s(max_tokens)
        body = {
            "model": request.model.gateway_model,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
            "temperature": request.temperature,
            # OpenAI's current name; GPT-5 on Azure rejects max_tokens, LiteLLM maps it for others
            "max_completion_tokens": max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": request.schema_name,
                    "schema": request.json_schema,
                    "strict": False,
                },
            },
            # tenant/run tags for gateway budgets and Langfuse (no content in metadata)
            "metadata": request.metadata,
            # LiteLLM's per-request timeout: long generations get the time they need
            "timeout": budget_s,
        }
        limits = httpx.Timeout(budget_s + CLIENT_TIMEOUT_MARGIN_S, connect=CONNECT_TIMEOUT_S)
        start = time.perf_counter()
        with tracer.start_as_current_span(
            f"chat {request.prompt_id}", attributes=_span_attrs(request)
        ) as span:
            try:
                resp = await self._post_with_retry(body, span, limits)
            except LlmError as exc:
                _observe_call(request, time.perf_counter() - start)
                raise self._failed_call(request, exc, time.perf_counter() - start) from exc
            _observe_call(request, time.perf_counter() - start)
            if resp.status_code == 408:  # the gateway cut the generation off: billed
                span.set_status(trace.StatusCode.ERROR, "408")
                raise self._failed_call(
                    request,
                    LlmError("gateway returned 408 (timed out)", billing="estimated"),
                    time.perf_counter() - start,
                )
            if resp.status_code >= 400:
                span.set_status(trace.StatusCode.ERROR, str(resp.status_code))
                raise self._failed_call(
                    request,
                    LlmError(f"gateway returned {resp.status_code}", billing="unbilled"),
                    time.perf_counter() - start,
                )
            try:
                payload = resp.json()
                choice = payload["choices"][0]
                content = choice["message"]["content"]
                usage = payload.get("usage") or {}
            except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
                span.set_status(trace.StatusCode.ERROR, "malformed response")
                raise self._failed_call(
                    request,
                    LlmError("malformed gateway response", billing="unbilled"),
                    time.perf_counter() - start,
                ) from exc
            span.set_attribute("gen_ai.usage.input_tokens", usage.get("prompt_tokens", 0))
            span.set_attribute("gen_ai.usage.output_tokens", usage.get("completion_tokens", 0))
            span.set_attribute("gen_ai.response.model", payload.get("model", ""))
        call_usage = _usage(
            request.model,
            usage.get("prompt_tokens", 0),
            usage.get("completion_tokens", 0),
            time.perf_counter() - start,
            (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
        )
        # an empty or length-cut reply is a (paid) failure, not an all-default answer
        if not isinstance(content, str) or not content.strip():
            raise LlmError(f"{request.prompt_id}: empty response", call_usage)
        if choice.get("finish_reason") == "length":
            raise LlmError(f"{request.prompt_id}: truncated response (max_tokens)", call_usage)
        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise LlmError(f"{request.prompt_id}: non-JSON response", call_usage) from exc
        return ChatResult(data=data, usage=call_usage, model_id=request.model.id, raw=content)

    @staticmethod
    def _failed_call(request: ChatRequest, exc: LlmError, seconds: float) -> LlmError:
        """Usage of a call that produced no answer, by how the provider bills it."""
        if exc.billing == "estimated":
            # the provider bills the prompt (and whatever it generated before the cut-off,
            # unknown here): estimate the prompt, price it, flag it - a lower bound
            prompt_tokens = _estimate_tokens("".join(m.content for m in request.messages))
            usage = _usage(request.model, prompt_tokens, 0, seconds)
        elif isinstance(exc, _UnreachableError):
            usage = Usage(wall_time_s=seconds)  # nothing reached the provider
        else:
            usage = Usage(llm_calls=1, wall_time_s=seconds)  # rejected: explicit 0, flagged
        return LlmError(str(exc), usage, billing=exc.billing)


def _observe_call(request: ChatRequest, seconds: float) -> None:
    """Gateway latency for ``/metrics`` (timing and model id only, never content)."""
    record_llm_call_duration(request.model.id, seconds)


Responder = Callable[[ChatRequest], dict[str, Any]]


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


class FakeChat:
    """Deterministic fake: cassette replay first, then the scripted ``responder``.

    ``responder=None`` is replay-only (recorded real-model runs): a request without a
    cassette raises ``CassetteMissError`` instead of being answered by a heuristic."""

    def __init__(self, responder: Responder | None, cassette_dir: str | Path | None = None) -> None:
        self._responder = responder
        self._cassettes: dict[str, dict[str, Any]] = {}
        self._usage: dict[str, Usage] = {}
        self.calls: list[ChatRequest] = []
        if cassette_dir is not None and Path(cassette_dir).is_dir():
            for path in sorted(Path(cassette_dir).rglob("*.json")):  # incl. <model>/ subdirs
                entry = json.loads(path.read_text(encoding="utf-8"))
                self._cassettes[entry["key"]] = entry["response"]
                if entry.get("usage"):
                    self._usage[entry["key"]] = Usage.model_validate(entry["usage"])

    async def complete(self, request: ChatRequest) -> ChatResult:
        self.calls.append(request)
        with tracer.start_as_current_span(
            f"chat {request.prompt_id}", attributes=_span_attrs(request)
        ):
            cached = self._cassettes.get(request.cache_key())
            if cached is not None:
                data = cached
            elif self._responder is not None:
                data = self._responder(request)
            else:
                raise CassetteMissError(
                    f"no cassette for {request.prompt_id} on {request.model.id} "
                    f"(key {request.cache_key()[:16]}); record it first"
                )
        prompt_text = "".join(m.content for m in request.messages)
        out = json.dumps(data)
        recorded = self._usage.get(request.cache_key()) if cached is not None else None
        return ChatResult(
            data=data,
            # usage recorded with the real call when replaying; otherwise an estimate
            usage=recorded
            or _usage(request.model, _estimate_tokens(prompt_text), _estimate_tokens(out), 0.0),
            model_id=request.model.id,
            raw=out,
        )


def record_cassette(
    directory: str | Path,
    request: ChatRequest,
    response: dict[str, Any],
    usage: Usage | None = None,
) -> Path:
    """Store a response (and the real call's usage) for deterministic replay."""
    path = Path(directory) / f"{request.prompt_id}-{request.cache_key()[:16]}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry: dict[str, Any] = {
        "key": request.cache_key(),
        "prompt_id": request.prompt_id,
        "response": response,
    }
    if usage is not None:
        entry["usage"] = usage.model_dump(mode="json")
    path.write_text(json.dumps(entry, indent=2, sort_keys=True))
    return path


class RecordingChat:
    """Wraps a real ``ChatClient`` and stores every response + usage as a cassette under
    ``<directory>/<model id>/`` (``bomagent record``). Replay: ``FakeChat(..., directory)``.

    Only the request key (hash), the prompt id, the parsed response and usage are stored;
    no API keys or headers ever reach a cassette."""

    def __init__(self, inner: ChatClient, directory: str | Path) -> None:
        self._inner = inner
        self._directory = Path(directory)
        self.recorded: list[Path] = []

    async def complete(self, request: ChatRequest) -> ChatResult:
        result = await self._inner.complete(request)
        self.recorded.append(
            record_cassette(self._directory / request.model.id, request, result.data, result.usage)
        )
        return result


def resolve_model(catalog: Catalog, model_id: str) -> ModelSpec:
    return catalog.get(model_id)
