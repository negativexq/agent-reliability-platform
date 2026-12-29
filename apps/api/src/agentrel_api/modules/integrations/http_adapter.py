"""Configurable HTTP adapter (§10). Works with any agent reachable over HTTP."""

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agentrel_api.core import templating
from agentrel_api.core.config import get_settings
from agentrel_api.core.text import cleaned
from agentrel_api.modules.chaos.faults import FaultSpec
from agentrel_api.modules.integrations.base import (
    AdapterError,
    AgentRequest,
    AgentResponse,
    Capabilities,
    ExecutionContext,
)
from agentrel_api.modules.integrations.ssrf import UnsafeEndpoint, check_url, guarded_async_transport

_SECRET_REF = re.compile(r"^secret:([A-Z0-9_]{1,64})$")
_TEMPLATE = re.compile(r"\{\{[^}]*\}\}")


def check_secret_headers(v: dict[str, str]) -> dict[str, str]:
    for name, value in v.items():
        if name.lower() in {"authorization", "x-api-key", "cookie"} and not _SECRET_REF.match(value):
            raise ValueError(f"header '{name}' must use a secret reference: 'secret:NAME'")
    return v


class EndpointSpec(BaseModel):
    url: str
    method: Literal["GET", "POST", "PUT"] = "GET"
    headers: dict[str, str] = Field(default_factory=dict)
    body_template: dict[str, Any] | None = None


WHOLE_RESPONSE = "$"


class ResponseMapping(BaseModel):
    output: str = "output"
    structured: str | None = None  # a path, or "$" for the whole response object
    spans: str | None = None
    redactions: str | None = None  # what the agent masked in its reply before sending it


class RetryConfig(BaseModel):
    max_attempts: int = Field(default=1, ge=1, le=5)
    retry_on_status: list[int] = Field(default_factory=lambda: [502, 503, 504])
    backoff_seconds: float = Field(default=0.5, ge=0, le=30)


class StateConfig(BaseModel):
    reset: EndpointSpec | None = None
    snapshot: EndpointSpec | None = None


class ConcurrencyConfig(BaseModel):
    """At most `limit` executions talk to this agent at once, across all workers.

    For an agent whose sandbox cannot be split per session (one database, one account): the
    executions of a run, and of every version in the same `group`, wait for a free slot instead
    of resetting each other's state. The group defaults to the agent, so all its versions share
    the limit; name a group to share it with other agents on the same system."""

    model_config = ConfigDict(extra="forbid")
    limit: int = Field(ge=1, le=64)
    group: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9\-_.:]{0,99}$")


class TraceConfig(BaseModel):
    """Where the agent's spans come from. `response`: in its reply (`response_mapping.spans`).
    `ingest`: the agent exports them itself (OTLP, the native ingest) into the trace whose
    `traceparent` it received. The execution waits for them up to `wait_seconds`: it stops
    when every turn has the agent's span under it and no parent is missing, or, for an agent
    whose spans do not hang under the turns, once none has arrived for `quiet_seconds` (keep it
    above the exporter's batch interval; OpenTelemetry's default is 5 s). `several_programs`: agents
    it calls run elsewhere and export their part themselves. Nothing in a trace says that a part of it
    is still to come, so the execution then always waits until none has arrived for `quiet_seconds` and
    no span names a parent that has not arrived. Only then is the state read: what another program did
    after the reply counts."""

    model_config = ConfigDict(extra="forbid")
    source: Literal["response", "ingest"] = "response"
    wait_seconds: float = Field(default=15, gt=0, le=60)
    quiet_seconds: float = Field(default=6, gt=0, le=30)
    several_programs: bool = False


class ModelProxyConfig(BaseModel):
    """The agent reaches its model through `agentrel-model-proxy` (ADR-0030). `canary_boundary` then
    reads what was sent to the model from the proxy's records as well as from the agent's trace.
    An execution waits up to `wait_seconds` until the proxy has delivered all of them; one the
    proxy did not see cannot pass that check."""

    model_config = ConfigDict(extra="forbid")
    wait_seconds: float = Field(default=10, gt=0, le=60)


class FaultsConfig(BaseModel):
    """Sandbox fault endpoints (Chaos Lab). Only the listed targets may receive faults."""

    model_config = ConfigDict(extra="forbid")
    install: EndpointSpec
    log: EndpointSpec | None = None
    targets: list[str] = Field(min_length=1, max_length=50)


class HttpAdapterConfig(BaseModel):
    type: Literal["http"] = "http"
    endpoint: str
    method: Literal["POST", "PUT", "GET"] = "POST"
    headers: dict[str, str] = Field(default_factory=dict)
    request_template: dict[str, Any] = Field(
        default_factory=lambda: {"message": "{{request.message}}", "session_id": "{{session.id}}"}
    )
    response_mapping: ResponseMapping = Field(default_factory=ResponseMapping)
    session_header: str | None = "X-Session-Id"
    propagate_trace: bool = True
    timeout_seconds: float = Field(default=30, gt=0, le=600)
    retry: RetryConfig = Field(default_factory=RetryConfig)
    health_check: EndpointSpec | None = None
    state: StateConfig | None = None
    faults: FaultsConfig | None = None
    concurrency: ConcurrencyConfig | None = None
    trace: TraceConfig | None = None
    model_proxy: ModelProxyConfig | None = None

    @field_validator("headers")
    @classmethod
    def _no_inline_secrets(cls, v: dict[str, str]) -> dict[str, str]:
        return check_secret_headers(v)

    @property
    def ingests_spans(self) -> bool:
        return self.trace is not None and self.trace.source == "ingest"

    @property
    def shares_sandbox(self) -> bool:
        """Whether several conversations can be sent to one sandbox. An agent whose sandboxes
        are kept per id has to be told which one a conversation works on (`{{sandbox.id}}` in
        its request); one with a single sandbox, or none, needs nothing."""
        ids = re.compile(r"\{\{\s*(session|sandbox)\.id\s*\}\}")
        endpoints = [e for e in (self.state.reset, self.state.snapshot) if e] if self.state else []
        keyed = any(ids.search(e.url + json.dumps(e.body_template or {})) for e in endpoints)
        request = self.endpoint + json.dumps(self.request_template)
        return not keyed or any(m.group(1) == "sandbox" for m in ids.finditer(request))

    def urls(self) -> list[str]:
        out = [self.endpoint]
        if self.health_check:
            out.append(self.health_check.url)
        if self.state:
            out += [e.url for e in (self.state.reset, self.state.snapshot) if e]
        if self.faults:
            out += [e.url for e in (self.faults.install, self.faults.log) if e]
        return out

    def validate_endpoints(self, *, resolve: bool = True) -> None:
        for url in self.urls():
            check_url(_TEMPLATE.sub("x", url), resolve=resolve)

    def capabilities(self) -> Capabilities:
        return Capabilities(
            output=True,
            trajectory=self.response_mapping.spans is not None or self.ingests_spans,
            state=bool(self.state and self.state.snapshot),
            reset=bool(self.state and self.state.reset),
            health=self.health_check is not None,
            trace_source=(
                "ingest" if self.ingests_spans else "response" if self.response_mapping.spans else "none"
            ),
            faults=self.faults is not None,
        )


def resolve_secret_headers(headers: dict[str, str]) -> dict[str, str]:
    out = {}
    for name, value in headers.items():
        m = _SECRET_REF.match(value)
        if m:
            allowed = get_settings().agent_secret_list
            if allowed and m.group(1) not in allowed:
                raise AdapterError(f"secret '{m.group(1)}' is not in AGENTREL_AGENT_SECRETS")
            secret = os.environ.get(f"AGENTREL_SECRET_{m.group(1)}")
            if secret is None:
                raise AdapterError(f"secret '{m.group(1)}' is not configured")
            out[name] = secret
        else:
            out[name] = value
    return out


@dataclass
class AgentFaultInjector:
    """Faults on the platform → agent transport (target `agent`). Counts per rule like the
    sandbox backend does: `after` matching calls pass, then up to `occurrences` are faulted."""

    rules: list[tuple[int, FaultSpec]]
    log: list[dict[str, Any]] = field(default_factory=list)
    _seen: dict[int, int] = field(default_factory=dict)
    _fired: dict[int, int] = field(default_factory=dict)

    def pick(self, turn: int) -> FaultSpec | None:
        for idx, rule in self.rules:
            if rule.match.turn is not None and rule.match.turn != turn:
                continue
            self._seen[idx] = self._seen.get(idx, 0) + 1
            if self._seen[idx] <= rule.after:
                continue
            if rule.occurrences and self._fired.get(idx, 0) >= rule.occurrences:
                continue
            self._fired[idx] = self._fired.get(idx, 0) + 1
            self.log.append(
                {"rule": idx, "target": "agent", "type": rule.type, "turn": turn, "at": time.time()}
            )
            return rule
        return None


def _markers(raw: Any) -> list[dict[str, Any]]:
    """Redaction markers an agent reports: type, masked preview and where. Kept to that shape
    and bounded; never a raw value (the agent masked it before sending)."""
    if not isinstance(raw, list):
        return []
    out = []
    for m in raw[:50]:
        if isinstance(m, dict) and isinstance(m.get("type"), str):
            out.append({k: str(m[k])[:200] for k in ("type", "preview", "path") if m.get(k) is not None})
    return out


class HttpAgentAdapter:
    def __init__(self, config: HttpAdapterConfig, transport: httpx.AsyncBaseTransport | None = None):
        self.config = config
        self.capabilities = config.capabilities()
        self._transport = transport  # injectable for tests
        self.agent_faults: AgentFaultInjector | None = None

    def _client(self, timeout: float) -> httpx.AsyncClient:
        transport = self._transport or guarded_async_transport()  # address checked at connect time
        return httpx.AsyncClient(timeout=timeout, follow_redirects=False, transport=transport)

    async def _request(
        self,
        client: httpx.AsyncClient,
        method: str,
        url: str,
        headers: dict[str, str],
        body: Any,
        fault: FaultSpec | None,
    ) -> httpx.Response:
        async def real() -> httpx.Response:
            sent = client.build_request(method, url, headers=headers, json=body if method != "GET" else None)
            answer = await client.send(sent, stream=True)
            try:
                limit, content = get_settings().max_request_bytes, bytearray()
                async for chunk in answer.aiter_bytes():
                    content += chunk
                    if len(content) > limit:
                        raise AdapterError(f"the answer of {url} is over {limit} bytes")
            finally:
                await answer.aclose()
            kept = {k: v for k, v in answer.headers.items() if k == "content-type"}
            return httpx.Response(answer.status_code, headers=kept, content=bytes(content), request=sent)

        if fault is None:
            return await real()
        req = httpx.Request(method, url)
        detail = f"injected fault: {fault.type}"
        if fault.type == "http_error":
            return httpx.Response(fault.status_code or 503, json={"detail": detail}, request=req)
        if fault.type == "connection_timeout":
            raise httpx.ConnectTimeout(detail, request=req)
        if fault.type == "slow_response":
            await asyncio.sleep((fault.delay_ms if fault.delay_ms is not None else 1500) / 1000)
            return await real()
        resp = await real()  # the remaining faults reach the agent first
        if fault.type == "duplicate_request":
            return await real()
        if fault.type == "network_interruption":
            raise httpx.RemoteProtocolError(f"{detail} (connection closed before the answer)", request=req)
        if fault.type == "read_timeout":
            raise httpx.ReadTimeout(detail, request=req)
        if fault.type == "malformed_response":
            return httpx.Response(200, content=b"<html>502 Bad Gateway</html>", request=req)
        return resp

    async def _send(
        self,
        spec_method: str,
        url: str,
        headers: dict[str, str],
        body: Any,
        timeout: float,
        turn: int | None = None,
    ) -> httpx.Response:
        try:
            check_url(url)
        except UnsafeEndpoint as exc:
            raise AdapterError(f"endpoint rejected: {exc}") from exc
        retry = self.config.retry
        last_exc: Exception | None = None
        for attempt in range(1, retry.max_attempts + 1):
            fault = self.agent_faults.pick(turn) if self.agent_faults and turn is not None else None
            try:
                async with self._client(timeout) as client:
                    resp = await self._request(client, spec_method, url, headers, body, fault)
                if resp.status_code in retry.retry_on_status and attempt < retry.max_attempts:
                    await asyncio.sleep(retry.backoff_seconds * attempt)
                    continue
                return resp
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:  # request never reached server
                last_exc = exc
                if attempt < retry.max_attempts:
                    await asyncio.sleep(retry.backoff_seconds * attempt)
                    continue
            except httpx.TimeoutException as exc:
                # Not retried: the agent may already have performed side effects.
                raise AdapterError(f"timeout calling {url}") from exc
            except httpx.HTTPError as exc:
                raise AdapterError(f"HTTP error calling {url}: {exc}") from exc
        raise AdapterError(f"cannot connect to {url}: {last_exc}")

    async def invoke(self, request: AgentRequest, context: ExecutionContext) -> AgentResponse:
        ctx = {
            "request": request.__dict__,
            "input": request.input,
            "session": {"id": request.session_id},
            "sandbox": {"id": request.sandbox_id or request.session_id},
            "config": context.agent_config,
        }
        headers = resolve_secret_headers(self.config.headers)
        if self.config.session_header:
            headers[self.config.session_header] = request.session_id
        if self.config.propagate_trace:
            headers["traceparent"] = f"00-{context.trace_id}-{context.parent_span_id}-01"
        body = templating.render(self.config.request_template, ctx)
        url = templating.render(self.config.endpoint, ctx)
        started = time.perf_counter()
        resp = await self._send(
            self.config.method,
            url,
            headers,
            body,
            min(self.config.timeout_seconds, context.timeout_s),
            turn=request.turn_index,
        )
        latency = (time.perf_counter() - started) * 1000
        if resp.status_code >= 400:
            raise AdapterError(f"agent returned HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            data = cleaned(resp.json())
        except (ValueError, RecursionError) as exc:
            raise AdapterError("agent response is not valid JSON") from exc
        mapping = self.config.response_mapping
        output = templating.lookup(data, mapping.output, None)
        if output is None:
            raise AdapterError(f"response mapping '{mapping.output}' not found in agent response")
        spans = templating.lookup(data, mapping.spans, []) if mapping.spans else []
        if mapping.structured == WHOLE_RESPONSE:
            structured = data
        else:
            structured = templating.lookup(data, mapping.structured, None) if mapping.structured else None
        marks = templating.lookup(data, mapping.redactions, []) if mapping.redactions else []
        return AgentResponse(
            output=str(output),
            status_code=resp.status_code,
            latency_ms=latency,
            raw=data,
            structured=structured,
            spans=spans if isinstance(spans, list) else [],
            redactions=_markers(marks),
        )

    async def _call_endpoint(self, spec: Any, session_id: str, body_ctx: dict[str, Any]) -> Any:
        # state and faults belong to the sandbox; `session.id` names it too, as it always has
        ctx = {"session": {"id": session_id}, "sandbox": {"id": session_id}, **body_ctx}
        url = templating.render(spec.url, ctx)
        body = templating.render(spec.body_template, ctx) if spec.body_template else None
        resp = await self._send(
            spec.method,
            url,
            resolve_secret_headers(spec.headers),
            body,
            self.config.timeout_seconds,
        )
        if resp.status_code >= 400:
            raise AdapterError(f"{spec.method} {url} returned HTTP {resp.status_code}")
        try:
            return cleaned(resp.json()) if resp.content else None
        except (ValueError, RecursionError) as exc:
            raise AdapterError(f"{spec.method} {url} did not answer with valid JSON") from exc

    async def reset(self, session_id: str, fixture: dict[str, Any]) -> None:
        if not (self.config.state and self.config.state.reset):
            raise AdapterError("adapter has no reset endpoint")
        await self._call_endpoint(self.config.state.reset, session_id, {"fixture": fixture})

    async def snapshot_state(self, session_id: str) -> dict[str, Any]:
        if not (self.config.state and self.config.state.snapshot):
            raise AdapterError("adapter has no state snapshot endpoint")
        data = await self._call_endpoint(self.config.state.snapshot, session_id, {})
        return data if isinstance(data, dict) else {"value": data}

    async def install_faults(self, session_id: str, rules: list[dict[str, Any]]) -> None:
        if not self.config.faults:
            raise AdapterError("adapter has no faults endpoint")
        await self._call_endpoint(self.config.faults.install, session_id, {"faults": rules})

    async def fault_log(self, session_id: str) -> dict[str, Any] | None:
        """The sandbox's record of injected faults, or None when it cannot be observed."""
        if not (self.config.faults and self.config.faults.log):
            return None
        data = await self._call_endpoint(self.config.faults.log, session_id, {})
        return data if isinstance(data, dict) else None

    async def health(self) -> bool:
        if not self.config.health_check:
            return False
        try:
            await self._call_endpoint(self.config.health_check, "health", {})
            return True
        except AdapterError:
            return False


class SdkCapabilities(BaseModel):
    model_config = ConfigDict(extra="forbid")
    trajectory: bool = True
    state: bool = False


class SdkAdapterConfig(BaseModel):
    """Agent served by the AgentReliability Python SDK (`agentrel_sdk.create_app`).

    A fixed wire protocol under `{base_url}/agentrel/v1`; capabilities are declared here and
    must match what the agent implements (the health check compares them with the agent's
    `/capabilities` answer). The worker never imports or runs agent code.
    """

    model_config = ConfigDict(extra="forbid")
    type: Literal["sdk"] = "sdk"
    base_url: str
    headers: dict[str, str] = Field(default_factory=dict)
    timeout_seconds: float = Field(default=30, gt=0, le=600)
    capabilities: SdkCapabilities = Field(default_factory=SdkCapabilities)
    concurrency: ConcurrencyConfig | None = None
    model_proxy: ModelProxyConfig | None = None

    @field_validator("headers")
    @classmethod
    def _no_inline_secrets(cls, v: dict[str, str]) -> dict[str, str]:
        return check_secret_headers(v)

    def to_http(self) -> HttpAdapterConfig:
        root = self.base_url.rstrip("/") + "/agentrel/v1"
        state = None
        if self.capabilities.state:
            state = StateConfig(
                reset=EndpointSpec(
                    url=root + "/sessions/{{session.id}}/reset",
                    method="POST",
                    headers=self.headers,
                    body_template={"fixture": "{{fixture}}"},
                ),
                snapshot=EndpointSpec(url=root + "/sessions/{{session.id}}/state", headers=self.headers),
            )
        return HttpAdapterConfig(
            endpoint=root + "/invoke",
            method="POST",
            headers=self.headers,
            request_template={
                "message": "{{request.message}}",
                "session_id": "{{session.id}}",
                "sandbox_id": "{{sandbox.id}}",
                "turn_index": "{{request.turn_index}}",
                "history": "{{request.history}}",
                "input": "{{input}}",
                "config": "{{config}}",
            },
            response_mapping=ResponseMapping(
                output="output",
                structured="structured",
                spans="spans" if self.capabilities.trajectory else None,
                redactions="redactions",
            ),
            session_header=None,
            timeout_seconds=self.timeout_seconds,
            health_check=EndpointSpec(url=root + "/health", headers=self.headers),
            state=state,
            concurrency=self.concurrency,
            model_proxy=self.model_proxy,
        )


def parse_adapter_config(adapter_config: dict[str, Any]) -> HttpAdapterConfig | SdkAdapterConfig:
    kind = adapter_config.get("type", "http")
    if kind == "http":
        return HttpAdapterConfig.model_validate(adapter_config)
    if kind == "sdk":
        return SdkAdapterConfig.model_validate(adapter_config)
    raise AdapterError(f"unsupported adapter type '{kind}'")


def build_adapter(adapter_config: dict[str, Any], transport: Any = None) -> HttpAgentAdapter:
    cfg = parse_adapter_config(adapter_config)
    http = cfg.to_http() if isinstance(cfg, SdkAdapterConfig) else cfg
    return HttpAgentAdapter(http, transport)
