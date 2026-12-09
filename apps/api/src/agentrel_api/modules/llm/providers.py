"""Model provider adapters (§8 optional integrations, §14.2).

One wire protocol covers Ollama (`/v1`), LiteLLM proxy, vLLM and any OpenAI-compatible
server: `POST {base_url}/chat/completions`. The core platform works without any provider;
semantic evaluators simply report INCONCLUSIVE when none is configured.

Providers are plain data snapshots (`ProviderSpec`) so the worker can use them without a
database session.
"""

import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

from agentrel_api.core.config import get_settings
from agentrel_api.modules.integrations.ssrf import UnsafeEndpoint, check_url, guarded_async_transport

# Tests inject an in-process transport (fake OpenAI-compatible server).
provider_transport: httpx.AsyncBaseTransport | None = None

SECRET_REF = re.compile(r"^secret:([A-Z0-9_]{1,64})$")


class ProviderError(Exception):
    """The provider could not be reached or answered with an error (infrastructure)."""


class OutputFormatError(Exception):
    """The provider answered, but not with a usable structured document."""

    def __init__(self, message: str, raw: str, completion: "Completion | None" = None):
        super().__init__(message)
        self.raw = raw
        self.completion = completion


@dataclass(frozen=True)
class ProviderSpec:
    slug: str
    kind: str
    base_url: str
    default_model: str
    api_key_ref: str | None = None
    structured_output: str = "json_schema"
    timeout_seconds: float = 60
    reasoning_effort: str | None = None
    request_style: str = "chat"
    input_price_per_mtok: float | None = None
    output_price_per_mtok: float | None = None

    @classmethod
    def from_row(cls, row: Any) -> "ProviderSpec":
        return cls(
            slug=row.slug,
            kind=row.kind,
            base_url=row.base_url,
            default_model=row.default_model,
            api_key_ref=row.api_key_ref,
            structured_output=row.structured_output,
            timeout_seconds=row.timeout_seconds,
            reasoning_effort=row.reasoning_effort,
            request_style=row.request_style,
            input_price_per_mtok=row.input_price_per_mtok,
            output_price_per_mtok=row.output_price_per_mtok,
        )

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)

    @property
    def host(self) -> str:
        return urlsplit(self.base_url).hostname or ""


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0

    @property
    def total(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def add(self, other: "Usage") -> None:
        self.prompt_tokens += other.prompt_tokens
        self.completion_tokens += other.completion_tokens


@dataclass
class Completion:
    text: str
    model: str
    usage: Usage
    latency_ms: float
    parsed: Any = None
    cost_usd: float | None = None
    raw: dict[str, Any] = field(default_factory=dict)


def check_model_url(url: str, *, resolve: bool = True) -> None:
    check_url(url, resolve=resolve, allowlist=get_settings().model_hosts)


def _api_key(spec: ProviderSpec) -> str | None:
    if not spec.api_key_ref:
        return None
    m = SECRET_REF.match(spec.api_key_ref)
    if not m:
        raise ProviderError("api_key_ref must be a secret reference 'secret:NAME'")
    value = os.environ.get(f"AGENTREL_SECRET_{m.group(1)}")
    if value is None:
        raise ProviderError(f"secret '{m.group(1)}' is not configured (set AGENTREL_SECRET_{m.group(1)})")
    return value


_THINK = re.compile(r"<think>.*?</think>", re.S | re.I)
_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.S)


def extract_json(text: str) -> Any:
    """Parses a JSON document from model text: tolerates reasoning blocks and code fences,
    nothing else (no "best effort" repair that could invent values)."""
    cleaned = _THINK.sub("", text).strip()
    m = _FENCE.match(cleaned)
    if m:
        cleaned = m.group(1).strip()
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                return json.loads(cleaned[start : end + 1])
            except json.JSONDecodeError:
                pass
    raise OutputFormatError("model output is not valid JSON", text)


def estimate_cost(spec: ProviderSpec, usage: Usage) -> float | None:
    if spec.input_price_per_mtok is None or spec.output_price_per_mtok is None:
        return None
    return (
        usage.prompt_tokens * spec.input_price_per_mtok + usage.completion_tokens * spec.output_price_per_mtok
    ) / 1_000_000


REASONING_HEADROOM_TOKENS = 4000


async def complete(
    spec: ProviderSpec,
    messages: list[dict[str, str]],
    *,
    model: str | None = None,
    temperature: float = 0.0,
    max_tokens: int = 800,
    json_schema: dict[str, Any] | None = None,
    schema_name: str = "result",
    seed: int | None = 7,
) -> Completion:
    if spec.kind != "openai_compatible":
        raise ProviderError(f"unsupported provider kind '{spec.kind}'")
    url = spec.base_url.rstrip("/") + "/chat/completions"
    try:
        check_model_url(url)
    except UnsafeEndpoint as exc:
        raise ProviderError(f"provider endpoint rejected: {exc}") from exc
    body: dict[str, Any] = {"model": model or spec.default_model, "messages": messages, "stream": False}
    if spec.request_style == "reasoning":
        # The limit covers the hidden reasoning too: `max_tokens` alone could be spent on
        # thinking and leave an empty answer. Sampling parameters are refused while it reasons.
        body["max_completion_tokens"] = max_tokens + REASONING_HEADROOM_TOKENS
    else:
        body["temperature"] = temperature
        body["max_tokens"] = max_tokens
        if seed is not None:
            body["seed"] = seed
    if spec.reasoning_effort:
        body["reasoning_effort"] = spec.reasoning_effort
    if json_schema is not None:
        if spec.structured_output == "json_schema":
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": json_schema, "strict": True},
            }
        elif spec.structured_output == "json_object":
            body["response_format"] = {"type": "json_object"}
    headers = {"Content-Type": "application/json"}
    key = _api_key(spec)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(
            timeout=spec.timeout_seconds,
            follow_redirects=False,
            transport=provider_transport or guarded_async_transport(),
        ) as client:
            resp = await client.post(url, json=body, headers=headers)
    except httpx.TimeoutException as exc:
        raise ProviderError(f"provider timed out after {spec.timeout_seconds:.0f}s") from exc
    except httpx.HTTPError as exc:
        raise ProviderError(f"cannot reach provider {spec.slug}: {exc}") from exc
    latency = (time.perf_counter() - started) * 1000
    if resp.status_code >= 400:
        raise ProviderError(f"provider returned HTTP {resp.status_code}: {resp.text[:300]}")
    try:
        data = resp.json()
        choice = data["choices"][0]["message"]
        text = choice.get("content") or ""
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ProviderError("provider response is not an OpenAI-compatible chat completion") from exc
    u = data.get("usage") or {}
    usage = Usage(int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0))
    out = Completion(
        text=text,
        model=str(data.get("model") or body["model"]),
        usage=usage,
        latency_ms=latency,
        cost_usd=estimate_cost(spec, usage),
        raw={"id": data.get("id"), "finish_reason": data["choices"][0].get("finish_reason")},
    )
    if json_schema is not None:
        try:
            out.parsed = extract_json(text)
        except OutputFormatError as exc:
            raise OutputFormatError(str(exc), text, completion=out) from exc
    return out
