"""The HTTP face of the proxy.

    ANY  /v1/{path}   forwarded to the provider as it came; the answer is passed on as it arrives
    GET  /health

An agent uses it by changing the base URL of its model client. The `traceparent` header of a call
says which execution it belongs to; it is read here and not sent to the provider.
"""

import asyncio
import contextlib
import hmac
import logging
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field

import httpx
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from agentrel_model_proxy.recorder import Full, Recorder
from agentrel_model_proxy.search import examine

log = logging.getLogger("agentrel_model_proxy")
_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
_OURS = {"host", "content-length", "expect", "traceparent", "tracestate", "baggage"}
_CREDENTIALS = {"authorization", "api-key", "x-api-key"}
_LARGE = 256 * 1024  # searched in a thread, so other calls are not held up


@dataclass
class Config:
    upstream: str  # the provider's base URL, e.g. https://api.openai.com/v1
    # The provider's key, kept here so that an agent without it cannot go around the proxy; the
    # agent then authenticates with `agent_key`.
    upstream_key: str | None = field(default=None, repr=False)
    agent_key: str | None = field(default=None, repr=False)
    max_body: int = 20 * 1024 * 1024
    timeout_s: float = 600

    def __post_init__(self) -> None:
        url = httpx.URL(self.upstream)
        if url.scheme not in ("http", "https") or not url.host:
            raise ValueError("the upstream is an http(s) URL, e.g. https://api.openai.com/v1")
        if self.upstream_key and not self.agent_key:
            raise ValueError("a proxy that holds the provider's key needs a key for the agent as well")


def _credential(headers: Mapping[str, str]) -> tuple[str, str]:
    """The key a client sent and the header it was in: OpenAI's, Azure's and Anthropic's clients each
    use another."""
    if given := headers.get("authorization"):
        scheme, _, value = given.partition(" ")
        return "authorization", value.strip() if scheme.lower() == "bearer" else given
    name = next((n for n in ("x-api-key", "api-key") if headers.get(n)), "authorization")
    return name, headers.get(name, "")


def _error(status: int, message: str) -> JSONResponse:
    """In the shape model clients expect."""
    body = {"error": {"message": f"agentrel-model-proxy: {message}", "type": "proxy_error", "code": None}}
    return JSONResponse(body, status_code=status)


async def _read(request: Request, limit: int) -> bytes | None:
    parts, size = [], 0
    async for part in request.stream():
        size += len(part)
        if size > limit:
            return None
        parts.append(part)
    return b"".join(parts)


def create_app(
    config: Config, recorder: Recorder, *, transport: httpx.AsyncBaseTransport | None = None
) -> Starlette:
    provider = httpx.AsyncClient(
        timeout=httpx.Timeout(config.timeout_s, connect=10),
        limits=httpx.Limits(max_connections=None, max_keepalive_connections=50),
        transport=transport,
    )
    upstream = config.upstream.rstrip("/")

    async def forward(request: Request) -> Response:
        key_header, given = _credential(request.headers)
        if config.agent_key and not hmac.compare_digest(given.encode(), config.agent_key.encode()):
            return _error(401, "wrong or missing key")
        path = request.path_params["path"]
        if any(part in ("..", ".") for part in path.split("/")):
            return _error(400, "the path must not climb")
        body = await _read(request, config.max_body)
        if body is None:
            return _error(413, f"the request is larger than {config.max_body} bytes")
        args = {
            "path": path,
            "query": request.url.query,
            "body": body,
            "content_type": request.headers.get("content-type", ""),
            "encoding": request.headers.get("content-encoding", ""),
            "traceparent": request.headers.get("traceparent", ""),
        }
        if len(body) > _LARGE:
            record = await asyncio.to_thread(examine, **args)
        else:
            record = examine(**args)
        if body or record["found"]:  # listing models carries nothing to a model
            try:
                recorder.add(record)
            except Full:
                return _error(503, "records are not reaching the platform, so nothing is forwarded")

        named = {h.strip().lower() for h in request.headers.get("connection", "").split(",")}
        drop = _HOP | _OURS | named | (_CREDENTIALS if config.upstream_key else set())
        headers = [(k, v) for k, v in request.headers.items() if k not in drop]
        if config.upstream_key:
            bearer = "Bearer " if key_header == "authorization" else ""
            headers.append((key_header, bearer + config.upstream_key))
        # the path as it was written: a decoded one could name something else
        raw = request.scope.get("raw_path", b"").decode("ascii", "replace").split("?")[0]
        rest = raw.partition("/v1/")[2] or path
        url = f"{upstream}/{rest}" + (f"?{request.url.query}" if request.url.query else "")
        try:
            answer = await provider.send(
                provider.build_request(request.method, url, headers=headers, content=body or None),
                stream=True,
            )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            log.warning("the provider did not answer: %s", type(exc).__name__)
            timed_out = isinstance(exc, httpx.TimeoutException)
            return _error(504 if timed_out else 502, f"the provider did not answer ({type(exc).__name__})")

        async def chunks() -> AsyncIterator[bytes]:
            try:
                async for chunk in answer.aiter_raw():
                    yield chunk
            finally:
                await answer.aclose()

        out = StreamingResponse(chunks(), status_code=answer.status_code)
        out.raw_headers = [
            (k.lower(), v) for k, v in answer.headers.raw if k.lower().decode("latin-1") not in _HOP
        ]
        return out

    async def health(_: Request) -> Response:
        problem = recorder.problem or ("a record was lost: restart the proxy" if recorder.lost else None)
        ok = problem is None
        body = {"status": "ok" if ok else "degraded", "waiting": len(recorder.queue)}
        if recorder.refused:
            body["refused"] = recorder.refused  # sent without their content
        if problem:
            body["problem"] = problem
        return JSONResponse(body, status_code=200 if ok else 503)

    @contextlib.asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        task = asyncio.create_task(recorder.run())
        yield
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await recorder.close()
        await provider.aclose()

    methods = ["GET", "POST", "PUT", "PATCH", "DELETE"]
    return Starlette(
        routes=[Route("/health", health), Route("/v1/{path:path}", forward, methods=methods)],
        lifespan=lifespan,
    )
