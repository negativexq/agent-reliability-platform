"""MCP servers behind the gateway (ADR-0021 stage 5), reached over streamable HTTP.

The gateway is the client of each server in its own name. With `auth` it takes tokens with the
client credentials grant (MCP extension `io.modelcontextprotocol/oauth-client-credentials`):
the server's 401 names its protected resource metadata (RFC 9728), that names the
authorization server, whose metadata (RFC 8414) must carry the configured issuer; the token is
requested for the server's URL (RFC 8707) and kept until it expires or the server refuses it.
The agent's own credential never leaves the gateway.

Both protocol eras are spoken: the first call finds out which one the server takes
(`server/discover`, else the `initialize` handshake); later calls to a 2026-07-28 server go out
as single requests without probing again. A call opens its own connection, so a legacy server
sees one short session per call.

A tool can also answer with a question to the user, or with the number of work that it has started
(ADR-0069). The server is told which of these the caller can take (`Offer`), and an answer that the caller
cannot take is an error of the kind `asked`: the tool did nothing yet, and nobody can answer it.
"""

import contextlib
import logging
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, cast

import anyio
import httpx2
import mcp_types as types
from mcp.client.auth import OAuthClientProvider, OAuthFlowError, TokenStorage
from mcp.client.auth.extensions.client_credentials import (
    ClientCredentialsOAuthProvider,
    PrivateKeyJWTOAuthProvider,
    SignedJWTParameters,
)
from mcp.client.client import Client
from mcp.client.extension import ClientExtension
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.shared.exceptions import MCPError
from mcp_types import (
    CONNECTION_CLOSED,
    HEADER_MISMATCH,
    INVALID_PARAMS,
    MISSING_REQUIRED_CLIENT_CAPABILITY,
    PARSE_ERROR,
    REQUEST_TIMEOUT,
    RequestParamsMeta,
)
from mcp_types.version import MODERN_PROTOCOL_VERSIONS
from pydantic import Discriminator, Tag, TypeAdapter, ValidationError

from agentrel_gateway.config import McpServer, resolve
from agentrel_gateway.pins import GONE, Definition, definition, differs

log = logging.getLogger("agentrel_gateway")
CLIENT_INFO = types.Implementation(name="agentrel-gateway", version="0.1.0")
TOOLS_TTL_S = 60
TASKS = "io.modelcontextprotocol/tasks"
OVER = ("completed", "failed", "cancelled")  # the states in which a task stays
# between two looks at a task: at least, when the server does not say, and at most. A server that says "in a
# year" would have its work forgotten
POLL_S = (0.2, 2.0, 3600.0)


class UpstreamError(Exception):
    """A call that got no result: `kind` is timeout, unreachable, auth, protocol, too_large, or asked (the
    tool wants something from the caller first). `unknown`: it was sent, and nothing the server said tells
    what became of it. `of_user`: what an `asked` one wants is an answer of the user."""

    def __init__(self, kind: str, message: str, unknown: bool = False, of_user: bool = False) -> None:
        super().__init__(message)
        self.kind, self.message, self.unknown, self.of_user = kind, message, unknown, of_user


@dataclass(frozen=True)
class Offer:
    """What the caller of a tool can take beside a result: work that goes on after the call, and a question
    to the user of one of these `kinds` (`form`, `url`). None: no question at all, not even "send it again".
    With an answer to an earlier question, and the state that the tool gave with it."""

    kinds: frozenset[str] | None = None
    responses: dict[str, Any] | None = None
    state: str | None = None

    @property
    def actions(self) -> set[str]:
        """What the agent's client says that its user did with the question."""
        return {str(getattr(r, "action", "")) for r in (self.responses or {}).values()} - {""}

    @property
    def said_no(self) -> bool:
        return bool(self.actions - {"accept"})


class Started(types.Result):
    """The server's answer for work that it has started and that goes on after the call."""

    result_type: Literal["task"] = "task"
    task_id: str
    status: Literal["working", "input_required", "completed", "failed", "cancelled"]
    poll_interval_ms: float | None = None

    @property
    def over(self) -> bool:
        return self.status in OVER

    @property
    def every_s(self) -> float:
        least, usual, most = POLL_S
        # `least` comes first: a wish that is no number does not count
        return usual if self.poll_interval_ms is None else min(max(least, self.poll_interval_ms / 1000), most)


class _State(Started):
    """What `tasks/get` says. It is a plain result, so its `resultType` is another."""

    result_type: str = "complete"  # type: ignore[assignment]
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None


@dataclass(frozen=True)
class TaskNow:
    """How work that the server has started stands. `gone`: the server does not know it any more."""

    status: Literal["working", "input_required", "completed", "failed", "cancelled", "gone"]
    every_s: float = POLL_S[1]
    result: types.CallToolResult | None = None  # of one that is completed
    why: str = ""  # of one that failed, in the server's words

    @property
    def over(self) -> bool:
        return self.status in OVER


class _TaskParams(types.RequestParams):
    task_id: str


class _GetTask(types.Request[_TaskParams, Literal["tasks/get"]]):
    method: Literal["tasks/get"] = "tasks/get"
    params: _TaskParams
    name_param: ClassVar[str | None] = "taskId"  # the header by which a balancer finds the server that has it


class _Tasks(ClientExtension):
    """Says that the caller can wait. The answer is read here (`_ANSWER`): a claim on it would make the MCP
    client build a reader of its own for every call."""

    identifier = TASKS


def _kind(raw: Any) -> str | None:
    said = raw.get("resultType") if isinstance(raw, Mapping) else None
    return "complete" if said is None else str(said)


# what an answer is, the server says in `resultType`, and not the fields that happen to be there: a question
# that also has a `content` is no result. One of a kind that is not known here does not follow the protocol
_ANSWER: TypeAdapter[Any] = TypeAdapter(
    Annotated[
        Annotated[types.CallToolResult, Tag("complete")]
        | Annotated[types.InputRequiredResult, Tag("input_required")]
        | Annotated[Started, Tag("task")],
        Discriminator(_kind),
    ]
)


def _needs_the_user(data: Any) -> bool:
    """Whether the server that cannot ask says that it is the user it would ask."""
    try:
        needs = types.MissingRequiredClientCapabilityErrorData.model_validate(data)
    except ValidationError:
        return False
    return needs.required_capabilities.elicitation is not None


def _asked_for(question: types.InputRequiredResult) -> set[str]:
    """What a question wants of the caller: `form` and `url`, or the method of anything else."""
    return {
        str(getattr(r.params, "mode", "form")) if isinstance(r, types.ElicitRequest) else r.method
        for r in (question.input_requests or {}).values()
    }


class _Counted(httpx2.AsyncByteStream):
    def __init__(self, inner: Any, http: "_Http") -> None:
        self.inner, self.http, self.read = inner, http, 0

    async def __aiter__(self) -> AsyncIterator[bytes]:
        async for chunk in self.inner:
            self.read += len(chunk)
            if self.read > self.http.limit:
                self.http.too_large = True
                self.http.scope.cancel()  # the MCP client would log a read error and go on waiting
                raise httpx2.ReadError("the answer is too large")
            yield chunk

    async def aclose(self) -> None:
        await self.inner.aclose()


class _Http(httpx2.AsyncClient):
    """The connection of one job. It knows whether a tool call was sent, which the MCP client's errors do not
    say, and reads no answer to the end that is larger than `limit`."""

    def __init__(self, limit: int, scope: anyio.CancelScope, **kw: Any) -> None:
        super().__init__(event_hooks={"response": [self._count]}, **kw)
        self.limit, self.scope = limit, scope
        self.called = self.too_large = False

    async def _count(self, response: httpx2.Response) -> None:
        response.stream = _Counted(response.stream, self)

    async def send(self, request: httpx2.Request, **kw: Any) -> httpx2.Response:
        call = b'"tools/call"' in request.content if request.method == "POST" else False
        self.called = self.called or call
        try:
            return await super().send(request, **kw)
        except (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout):
            self.called = self.called and not call  # no connection, so nothing was sent
            raise


class MemoryTokens(TokenStorage):
    """Tokens in this process only: a restarted gateway asks for a new one."""

    def __init__(self) -> None:
        self.tokens: OAuthToken | None = None
        self.client_info: OAuthClientInformationFull | None = None

    async def get_tokens(self) -> OAuthToken | None:
        return self.tokens

    async def set_tokens(self, tokens: OAuthToken) -> None:
        self.tokens = tokens

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        return self.client_info

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        self.client_info = client_info


def _leaf(exc: BaseException) -> BaseException:
    """The first real error inside the task groups' exception groups."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


def _classify(exc: BaseException) -> UpstreamError:
    exc = _leaf(exc)
    if isinstance(exc, UpstreamError):
        return exc
    if isinstance(exc, MCPError) and exc.code in (CONNECTION_CLOSED, REQUEST_TIMEOUT):
        # the client's own, and not the server's word
        if exc.code == REQUEST_TIMEOUT:
            return UpstreamError("timeout", "the MCP server did not answer in time")
        return UpstreamError("unreachable", "the connection to the MCP server was lost")
    if isinstance(exc, MCPError) and exc.code == MISSING_REQUIRED_CLIENT_CAPABILITY:
        needs = "the server needs something of the caller that it does not offer"
        return UpstreamError("asked", needs, of_user=_needs_the_user(exc.error.data))
    if isinstance(exc, MCPError):
        return UpstreamError("protocol", f"MCP error {exc.code}: {exc}"[:300])
    if isinstance(exc, OAuthFlowError):
        return UpstreamError("auth", f"authorization failed: {exc}"[:300])
    if isinstance(exc, httpx2.HTTPStatusError) and exc.response.status_code in (401, 403):
        return UpstreamError(
            "auth", f"the server refused the gateway's token (HTTP {exc.response.status_code})"
        )
    if isinstance(exc, httpx2.ConnectTimeout | httpx2.PoolTimeout):  # never connected: not sent
        return UpstreamError("unreachable", "the MCP server did not accept the connection in time")
    if isinstance(exc, httpx2.TimeoutException | TimeoutError):
        return UpstreamError("timeout", "the MCP server did not answer in time")
    if isinstance(exc, httpx2.HTTPError | OSError):
        return UpstreamError("unreachable", f"the MCP server is unreachable: {type(exc).__name__}")
    if isinstance(exc, ValidationError):
        return UpstreamError("protocol", "the MCP server's answer does not follow the protocol")
    log.warning("MCP call failed: %r", exc)
    return UpstreamError("protocol", f"the MCP call failed: {type(exc).__name__}")


def _answered(exc: BaseException) -> bool:
    """The server said that the call failed, so what became of it is known."""
    exc = _leaf(exc)
    if isinstance(exc, MCPError):  # the client says PARSE_ERROR of an answer it cannot read
        return exc.code not in (CONNECTION_CLOSED, REQUEST_TIMEOUT, PARSE_ERROR)
    if isinstance(exc, UpstreamError):
        return exc.kind == "asked"
    return isinstance(exc, OAuthFlowError | httpx2.HTTPStatusError)


class McpUpstream:
    def __init__(
        self,
        name: str,
        server: McpServer,
        path: Callable[[str], Path],
        transport: httpx2.AsyncBaseTransport | None = None,
        pins: dict[str, Definition] | None = None,
        max_response_bytes: int = 5 * 1024 * 1024,
    ) -> None:
        self.pins, self.limit = pins, max_response_bytes
        self.changed: dict[str, list[str]] = {}  # tool -> the parts that are not as pinned
        self.name, self.server, self.transport = name, server, transport
        self.headers = {h: resolve(v) for h, v in server.headers.items()}
        self.auth = self._provider(path)
        self.mode = "auto"  # then the version the server took, or "legacy"
        self.discovered: types.DiscoverResult | None = None
        self._tools: list[types.Tool] | None = None
        self._tools_at = 0.0
        self.by_upstream = {server.upstream_name(t): t for t in server.tools}

    def _provider(self, path: Callable[[str], Path]) -> OAuthClientProvider | None:
        a = self.server.auth
        if a is None:
            return None
        if a.client_secret is not None:
            return ClientCredentialsOAuthProvider(
                server_url=self.server.url,
                storage=MemoryTokens(),
                client_id=a.client_id,
                client_secret=resolve(a.client_secret),
                token_endpoint_auth_method=a.method,
                scope=a.scope,
                issuer=a.issuer,
            )
        assert a.private_key_file is not None
        jwt = SignedJWTParameters(
            issuer=a.client_id,
            subject=a.client_id,
            signing_key=path(a.private_key_file).read_text(),
            signing_algorithm=a.algorithm,
        )
        return PrivateKeyJWTOAuthProvider(
            server_url=self.server.url,
            storage=MemoryTokens(),
            client_id=a.client_id,
            assertion_provider=jwt.create_assertion_provider(),
            scope=a.scope,
            issuer=a.issuer,
        )

    def forwarded(self, headers: Mapping[str, str]) -> dict[str, str]:
        return {h: v for h in self.server.forward_headers if (v := headers.get(h.lower())) is not None}

    @contextlib.asynccontextmanager
    async def _connect(self, http: _Http, offer: Offer | None) -> AsyncIterator[Client]:
        pinned = self.mode not in ("auto", "legacy")
        async with (
            http,
            Client(
                streamable_http_client(self.server.url, http_client=http),
                mode=self.mode,
                prior_discover=self.discovered if pinned else None,
                read_timeout_seconds=self.server.timeout_s,
                client_info=CLIENT_INFO,
                cache=None,
                extensions=[_Tasks()] if offer is not None else None,
            ) as client,
        ):
            if self.mode == "auto":
                if client.protocol_version in MODERN_PROTOCOL_VERSIONS:
                    self.discovered = await client.session.discover()
                    self.mode = client.protocol_version
                else:
                    self.mode = "legacy"
            if offer is not None and offer.kinds and self.discovered is not None and self.mode != "legacy":
                _declare(client, offer.kinds, self.discovered)
            yield client

    async def _run(
        self, headers: Mapping[str, str], job: Callable[[Client], Any], offer: Offer | None = None
    ) -> Any:
        http: _Http | None = None
        try:
            with anyio.fail_after(self.server.timeout_s) as scope:
                http = _Http(
                    self.limit,
                    scope,
                    auth=self.auth,
                    # not compressed: a small answer could become a very large one while it is read
                    headers={"Accept-Encoding": "identity", **self.headers, **self.forwarded(headers)},
                    timeout=httpx2.Timeout(self.server.timeout_s),
                    transport=self.transport,
                )
                async with self._connect(http, offer) as client:
                    return await job(client)
            raise self._too_large(http)  # the only one that cancels the scope
        except BaseException as exc:  # noqa: BLE001 - every failure becomes a classified error
            if isinstance(exc, anyio.get_cancelled_exc_class()):
                raise
            if http is not None and http.too_large:
                raise self._too_large(http) from None
            err = _classify(exc)
            err.unknown = http is not None and http.called and not _answered(exc)
            if err.kind == "protocol":  # the server may have changed: find out again next time
                self.mode, self.discovered = "auto", None
            raise err from None

    def _too_large(self, http: _Http) -> UpstreamError:
        why = f"the MCP server's answer is larger than {self.limit} bytes"
        return UpstreamError("too_large", why, unknown=http.called)

    def offered(self, listed: list[types.Tool]) -> list[types.Tool]:
        """What the agent gets to see: with pins, their text, of the tools that are still as pinned."""
        if self.pins is None:
            return listed
        return [
            types.Tool.model_validate({**self.pins[name], "name": name})
            for name in dict.fromkeys(t.name for t in listed)
            if name not in self.changed
        ]

    def says_it_changes(self, tool: str) -> bool | None:
        """What the server says about the tool, by its pin or by the last list. None: it does not say, or was
        not asked yet. `destructiveHint` means nothing for a tool that only reads, and its default is no word
        of the server's."""
        if self.pins is not None:
            listed = [types.Tool.model_validate(d) for t, d in self.pins.items() if t == tool]
        else:
            listed = [t for t in self._tools or () if t.name == tool]
        said = [t.annotations for t in listed if t.annotations is not None]
        if any(a.read_only_hint is False or (a.read_only_hint is None and a.destructive_hint) for a in said):
            return True
        return False if any(a.read_only_hint for a in said) else None

    def takes(self, tool: str) -> dict[str, Any] | None:
        """The schema of the tool's arguments, by its pin or by the last list. None: it was not asked yet."""
        if self.pins is not None:
            return next((d.get("inputSchema") for t, d in self.pins.items() if t == tool), None)
        return next((t.input_schema for t in self._tools or () if t.name == tool), None)

    async def tools(self, headers: Mapping[str, str]) -> list[types.Tool]:
        """The configured tools as the server describes them, under the names the agent uses. Listed at
        most `TOOLS_TTL_S` ago; with pins, `changed` is as old as that."""
        if self._tools is not None and time.monotonic() - self._tools_at < TOOLS_TTL_S:
            return self._tools

        offered = [
            t.model_copy(update={"name": self.by_upstream[t.name]})
            for t in await self._run(headers, _listing)
            if t.name in self.by_upstream
        ]
        if self.pins is not None:
            found: dict[str, set[str]] = {}
            for t in offered:  # one listed twice is as pinned when each of them is
                d = definition(t) | {"name": self.server.upstream_name(t.name)}
                found.setdefault(t.name, set()).update(differs(self.pins[t.name], d))
            self.changed = {
                tool: sorted(parts) for tool in self.server.tools if (parts := found.get(tool, {GONE}))
            }
        self._tools, self._tools_at = offered, time.monotonic()
        return offered

    async def call(
        self, tool: str, arguments: dict[str, Any], meta: dict[str, Any], headers: Mapping[str, str]
    ) -> types.CallToolResult:
        """A call that wants a result and can take nothing else, as when the gateway reads a record."""
        return await self.ask(tool, arguments, meta, headers, None)  # type: ignore[return-value]

    async def ask(
        self,
        tool: str,
        arguments: dict[str, Any],
        meta: dict[str, Any],
        headers: Mapping[str, str],
        offer: Offer | None,
    ) -> types.CallToolResult | types.InputRequiredResult | Started:
        """A call that can also be answered with what is in the `offer`, and with nothing else."""
        name = self.server.upstream_name(tool)

        async def one_request(client: Client) -> Any:
            # The result goes to the agent as it came: the gateway neither validates it against
            # the tool's output schema nor lists the tools to do so (the agent's client does).
            request = types.CallToolRequest(
                params=types.CallToolRequestParams(
                    name=name,
                    arguments=arguments,
                    input_responses=offer.responses if offer else None,
                    request_state=offer.state if offer else None,
                    _meta=cast(RequestParamsMeta, meta) if meta else None,
                )
            )
            try:
                answer = await client.session.send_request(request, _ANSWER)
            except MCPError as exc:
                if exc.code != HEADER_MISMATCH:
                    raise
                # the tool mirrors arguments into headers: once it is listed the client sends them
                await _listing(client)
                answer = await client.session.send_request(request, _ANSWER)
            if isinstance(answer, types.InputRequiredResult):
                wants = _asked_for(answer)
                if offer is None or offer.kinds is None or not wants <= offer.kinds:
                    what = f"it asks for: {', '.join(sorted(wants)) or 'another try'}"
                    raise UpstreamError("asked", what, of_user=bool(wants & {"form", "url"}))
            if isinstance(answer, Started) and offer is None:
                raise UpstreamError("asked", "it wants to answer later")
            return answer

        return await self._run(headers, one_request, offer)  # type: ignore[no-any-return]

    async def task(self, task_id: str, headers: Mapping[str, str]) -> TaskNow:
        """How work that this server has started stands."""

        async def look(client: Client) -> TaskNow:
            request = _GetTask(params=_TaskParams(task_id=task_id))
            try:
                now = await client.session.send_request(request, _State)
            except MCPError as exc:
                if exc.code != INVALID_PARAMS:
                    raise
                return TaskNow("gone")
            if now.status == "completed":
                result = _ANSWER.validate_python(now.result)
                if not isinstance(result, types.CallToolResult):
                    raise UpstreamError("protocol", "the work is completed, and its result is none")
                return TaskNow(now.status, now.every_s, result)
            why = (now.error or {}).get("message") if now.status == "failed" else None
            return TaskNow(now.status, now.every_s, why=str(why or "")[:300])

        return await self._run(headers, look, Offer())  # type: ignore[no-any-return]


async def _listing(client: Client) -> list[types.Tool]:
    found: list[types.Tool] = []
    cursor: str | None = None
    for _ in range(50):
        page = await client.list_tools(cursor=cursor)
        found.extend(page.tools)
        cursor = page.next_cursor
        if not cursor:
            break
    return found


def _declare(client: Client, kinds: frozenset[str], server: types.DiscoverResult) -> None:
    """Tells the server which questions can be put to the user. The MCP client knows only all or none, and
    would say `url` for an agent that can show only a form."""
    session, usual = client.session, client.session._build_capabilities
    wanted = types.ElicitationCapability(
        form=types.FormElicitationCapability() if "form" in kinds else None,
        url=types.UrlElicitationCapability() if "url" in kinds else None,
    )
    session._build_capabilities = (  # type: ignore[method-assign]
        lambda version: usual(version).model_copy(update={"elicitation": wanted})
    )
    session.adopt(server)
