"""Gateway configuration (YAML), written by the operator.

Secrets are never in the file: `env:NAME` reads an environment variable when the gateway starts.
"""

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Self
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_ENV = re.compile(r"^env:([A-Z_][A-Z0-9_]*)$")
Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,64}$")]


class ConfigError(ValueError):
    pass


def resolve(value: str) -> str:
    """`env:NAME` → the variable's value; anything else as written."""
    m = _ENV.match(value)
    if not m:
        return value
    got = os.environ.get(m.group(1))
    if not got:
        raise ConfigError(f"environment variable {m.group(1)} is not set")
    return got


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AgentCredential(_Strict):
    """A caller the gateway accepts. The receipt's `act` comes from here, never from the request."""

    credential_id: Name
    token: str = Field(description="env:NAME holding the bearer token the agent sends")
    version_id: str | None = None
    artifact_digest: str | None = None
    # how the authorization server names this agent: the `act.sub` of the tokens issued to it
    actor: str | None = Field(default=None, min_length=1, max_length=256)
    # sub-agents that run behind this credential, and call with tokens issued to them
    delegates: list[Annotated[str, Field(min_length=1, max_length=256)]] = []


MAX_PROOF_AGE_S = 300


class KeyProof(_Strict):
    """The token counts only from whoever holds the key it was made for (RFC 9449)."""

    url: str = Field(description="this gateway's address, as the agent calls it")
    max_age_s: int = Field(default=60, ge=5, le=MAX_PROOF_AGE_S)
    # false: a token that is bound to no key is taken too, while the authorization server is changed
    required: bool = True

    @model_validator(mode="after")
    def _an_address(self) -> "KeyProof":
        u = urlsplit(self.url)
        if u.scheme not in ("https", "http") or not u.hostname or u.query or u.fragment:
            raise ValueError("proof.url is the gateway's own address, like https://gateway.example")
        return self


class SubjectTokens(_Strict):
    """Tokens that say who a call is for, from an authorization server the operator trusts
    (ADR-0034). The gateway verifies them and issues none."""

    issuer: str = Field(min_length=1, max_length=256)
    audience: str = Field(min_length=1, max_length=256, description="this gateway, as the token names it")
    jwks_url: str | None = None
    jwks_file: str | None = None  # relative to this file
    allow_http: bool = False  # jwks_url over plain http, on a network where nobody else can answer
    algorithms: list[Literal["ES256", "RS256", "EdDSA"]] = Field(
        default=["ES256", "RS256", "EdDSA"], min_length=1
    )
    # what the policy's ownership rules may read from a verified token: {customer_id: sub}
    principal: dict[str, str] = {}
    tenant_claim: str | None = None
    proof: KeyProof | None = None

    @model_validator(mode="after")
    def _one_source(self) -> "SubjectTokens":
        if (self.jwks_url is None) == (self.jwks_file is None):
            raise ValueError("give jwks_url or jwks_file, not both")
        if self.jwks_url is not None and not _safe_url(self.jwks_url, self.allow_http):
            raise ValueError("jwks_url must be https (http only on this machine, or with allow_http)")
        return self


def _safe_url(url: str, allow_http: bool) -> bool:
    """Whoever can change the answer of this address can name any user."""
    u = urlsplit(url)
    local = allow_http or u.hostname in ("localhost", "127.0.0.1", "::1")
    return bool(u.hostname) and (u.scheme == "https" or (u.scheme == "http" and local))


class Upstream(_Strict):
    url: str
    # sent on every call; values may be env:NAME. The agent's own headers are never passed on.
    headers: dict[str, str] = {}
    # request headers copied from the agent's call (e.g. a sandbox id); Authorization and Cookie never
    forward_headers: list[str] = []
    timeout_s: float = Field(default=10, gt=0, le=120)
    # calls to it at the same time: more are refused at once, so that one that hangs does not take the others'
    max_calls: int = Field(default=200, ge=1)
    # the upstream signs its responses: Ed25519 public keys by key id (base64)
    attestation_keys: dict[str, str] = {}

    @model_validator(mode="after")
    def _no_credentials_forwarded(self) -> "Upstream":
        if any(h.lower() in _BANNED_FORWARD for h in self.forward_headers):
            raise ValueError("the agent's credentials are never forwarded upstream (no token passthrough)")
        return self


class ApprovalLookup(_Strict):
    """The gateway reads the approval itself from the system of record; the agent only names it."""

    tool: str  # a configured route that returns the approval record
    id_arg: str = "approval_id"


HEADER = "header:"
PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")  # an argument: in a route's path, or as a value


class FailedIf(_Strict):
    """Another field of the same record that rules the work out: a label that is printed, a file that is
    closed. It is read after `done`, so a label with the right address on it is no failure."""

    field: str = Field(min_length=1)
    one_of: list[str] = Field(min_length=1)
    # why it is too late, for the agent to pass on: the gateway sees the field, and not what it means. Without
    # it the agent hears only that the record rules the work out, and may give a reason of its own
    message: str = Field(default="", max_length=300)

    @field_validator("message")
    @classmethod
    def _goes_in_a_header(cls, v: str) -> str:
        if not (v.isascii() and v.isprintable()):
            raise ValueError(
                "the agent gets it in an HTTP header: one line of plain ASCII. A model says it in the "
                "language of the conversation by itself"
            )
        return v.strip()


class LookupStatus(_Strict):
    """Where a lookup's answer says how far the call has come. What is in neither list is not decided yet, so
    a state the operator forgot does not become a yes or a no."""

    field: str = Field(min_length=1)  # `refund.status`; through a list, `refunds.status`, of each entry
    done: list[str] = Field(min_length=1)  # `{address}`: the value the call gave for that argument
    failed: list[str] = []
    failed_if: FailedIf | None = None

    @property
    def asked(self) -> set[str]:
        """The call's arguments that the record is compared with."""
        ruled_out = self.failed_if.one_of if self.failed_if else ()
        named = (*self.done, *self.failed, *ruled_out)
        return {m[1] for value in named if (m := PLACEHOLDER.fullmatch(value))}

    @model_validator(mode="after")
    def _one_meaning(self) -> "LookupStatus":
        if both := set(self.done) & set(self.failed):
            raise ValueError(f"status: {sorted(both)} cannot be done and failed")
        if self.failed_if and self.failed_if.field == self.field:
            raise ValueError("status: `failed_if` is for another field; what this one says goes in `failed`")
        return self


class LookupCodes(_Strict):
    """For a status page that says it with its HTTP status alone: 202 while it works, then 200, or a redirect
    to the result, which is not followed. Every other code decides nothing."""

    done: list[Literal[200, 201, 204, 302, 303]] = Field(min_length=1)
    # not those that say something about the question and not about the work: who asks (401, 403), too often
    # (429), or that the page is gone (404, 410), as it is some days after good work too
    failed: list[Literal[400, 409, 422, 424]] = []


class AnswerStatus(_Strict):
    """What a tool's own answer shows when the work is done (ADR-0054). That a tool answered does not say that
    it did anything. Every answer that shows neither is open, so a state the operator forgot, an empty answer
    or a renamed field is not taken for a yes."""

    field: str = Field(min_length=1)  # `refund.status`; through a list, of every entry
    done: list[str] = Field(min_length=1)  # `{address}`: the value the call gave for that argument
    failed: list[str] = []

    @property
    def asked(self) -> set[str]:
        """The call's arguments that the answer is compared with."""
        return {m[1] for v in (*self.done, *self.failed) if (m := PLACEHOLDER.fullmatch(v))}

    @model_validator(mode="after")
    def _one_meaning(self) -> "AnswerStatus":
        if both := set(self.done) & set(self.failed):
            raise ValueError(f"answer: {sorted(both)} cannot be done and failed")
        return self


class _Lookup(_Strict):
    """A record that the gateway reads by itself with another tool, by values of the call's own arguments or
    by the number that the tool gave the work in its answer."""

    what: ClassVar[str]  # its name in the configuration

    # a route, or a tool of an MCP server that the policy's `labels` say only reads
    tool: str
    args: dict[str, str] = {}  # the lookup's argument -> the call's argument
    # the lookup's argument -> where the call's answer has it: `job.id`, or `header:location`. Of an address
    # only the id is taken; the gateway never goes where an answer sends it
    args_from_answer: dict[str, str] = {}

    @property
    def asked(self) -> set[str]:
        """The call's arguments that the record is compared with."""
        return set()

    @model_validator(mode="after")
    def _asks_for_something(self) -> Self:
        if not self.args and not self.args_from_answer:
            raise ValueError(f"{self.what}: say with `args` or `args_from_answer` what the lookup asks for")
        if both := set(self.args) & set(self.args_from_answer):
            raise ValueError(f"{self.what}: {sorted(both)} is in `args` and in `args_from_answer`")
        if not all(w.removeprefix(HEADER).strip(". ") for w in self.args_from_answer.values()):
            raise ValueError(f"{self.what}: `args_from_answer` names a field or `header:<name>`")
        return self


class Reconcile(_Lookup):
    """How the gateway asks the system of record what became of a call whose answer it never
    saw (it stopped after sending it, or the connection was lost), or whose answer only said that the work
    was accepted. Typically looked up by the call's idempotency key."""

    what: ClassVar[str] = "reconcile"

    # the field of the lookup's answer that is non-empty exactly when the call took effect; a
    # 404 answer counts as empty, an answer without the field decides nothing
    found: str = ""
    # a call is decided not to have taken effect only this long after it was sent, so an
    # upstream still working on it is not caught half way
    settle_s: float = Field(default=60, ge=0)
    # for work that goes on after the call: the record is there, and only its status says what became of it.
    # With it, a call answered with 202 is looked up until the status is a final one
    status: LookupStatus | None = None
    status_code: LookupCodes | None = None  # instead of `found` and `status`
    # the record says whether the work is done, and no answer of the tool can (ADR-0063): it is read before
    # the agent hears anything. For a tool that writes one record while the next step reads another
    decides: bool = False
    # so long after the call was shown to be done the record is read once more. Another system may have
    # written the old value back, or a call that was given up arrived late (ADR-0064)
    look_again_s: float | None = Field(default=None, gt=0)

    @property
    def follows(self) -> bool:
        """Whether it can tell work that goes on from work that is done."""
        return self.status is not None or self.status_code is not None

    @property
    def can_say_no(self) -> bool:
        """Whether it can say of a call that was answered that the work was not done. Otherwise that stays
        open for as long as the record does not show it."""
        s = self.status_code or self.status
        return s is not None and bool(s.failed or getattr(s, "failed_if", None))

    @property
    def asked(self) -> set[str]:
        return self.status.asked if self.status else set()

    @model_validator(mode="after")
    def _final_states(self) -> "Reconcile":
        if (self.found == "") is (self.status_code is None) or (self.status and self.status_code):
            raise ValueError("reconcile: give `found`, with or without `status`, or `status_code`")
        if self.args_from_answer and not self.follows:
            raise ValueError("reconcile: `args_from_answer` needs `status`: only accepted work has an answer")
        if self.decides and not self.follows:
            raise ValueError("reconcile: `decides` needs `status`, or a record that is there would mean done")
        if self.look_again_s is not None and self.status is None:
            raise ValueError("reconcile: `look_again_s` needs `status`: it says what has to be there still")
        return self


class Shows(_Strict):
    """What a record has when it shows the change. There is no `failed`: one that shows something else does
    not show it."""

    field: str = Field(min_length=1)  # `booking.people`; through a list, of every entry
    done: list[str] = Field(min_length=1)  # `{people}`: the value the call gave for that argument


class FirstRecord(_Lookup):
    """The record that the tool itself writes, where another one decides (ADR-0067). It is read only when the
    one that decides says that the work was not done, to tell a call that changed nothing from one that is
    half done. Without it the gateway has only the tool's word for that."""

    what: ClassVar[str] = "first_record"

    found: str = Field(min_length=1)  # as for `reconcile`: empty, or a 404, means that there is no record
    status: Shows

    @property
    def asked(self) -> set[str]:
        return {m[1] for value in self.status.done if (m := PLACEHOLDER.fullmatch(value))}


class FactSource(_Strict):
    """Where the gateway reads a fact itself when the policy needs it and the session has not seen it."""

    tool: Name  # a GET route or an MCP tool, whose answer the observer turns into the fact
    # the lookup's argument -> the call's argument; by default the placeholders of the fact's own path
    args: dict[str, str] | None = None
    # `before_change`: a call that changes or sends something is decided with what the source says now, not
    # with what the session read before. The answer has to give everything the rules ask for under the path
    refresh: Literal["never", "before_change"] = "never"


class Route(_Strict):
    upstream: str
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE"] = "GET"
    path: str  # /orders/{order_id}: placeholders are filled from the arguments
    query: dict[str, str] = {}  # query parameter -> argument
    body: Literal["arguments", "none"] = "none"
    # arguments sent upstream but left out of the receipt's digest and preview (e.g. a one-time code)
    secret_args: list[str] = []
    # the upstream refuses calls without this gateway's capability token (the operator's declaration)
    enforced: bool = False
    approval: ApprovalLookup | None = None
    answer: AnswerStatus | None = None
    reconcile: Reconcile | None = None
    first_record: FirstRecord | Literal["same"] | None = None  # `same`: it writes the record that decides
    # what this lookup answers when there is nothing to find. The operator knows that, the agent
    # does not get to say it: signed into the receipt, or a wrong path would look like an answer
    empty_status: list[Literal[404, 410]] = []

    @model_validator(mode="after")
    def _only_a_lookup_finds_nothing(self) -> "Route":
        if self.empty_status and self.method != "GET":
            raise ValueError("empty_status is for GET routes: a change that finds nothing did not happen")
        if self.answer is not None and self.method == "GET":
            raise ValueError("answer is for tools that change something: a GET route has no work to do")
        if self.reconcile is not None and self.method == "GET":
            for name in ("decides", "look_again_s"):
                if getattr(self.reconcile, name):
                    raise ValueError(
                        f"reconcile: `{name}` is for tools that change something, not for a GET route"
                    )
        return self


_BANNED_FORWARD = {"authorization", "cookie", "proxy-authorization", "x-subject-token", "dpop"}


class McpAuth(_Strict):
    """The gateway's own client at the MCP server's authorization server: the client credentials
    grant (MCP extension io.modelcontextprotocol/oauth-client-credentials), with a client secret
    or a signed JWT assertion (RFC 7523). The server and its authorization server are found
    through RFC 9728 and RFC 8414 metadata; tokens are requested for the server's URL
    (RFC 8707) and only from `issuer`, so the credentials never go to another server."""

    issuer: str
    client_id: str
    client_secret: str | None = Field(default=None, description="env:NAME")
    method: Literal["client_secret_basic", "client_secret_post"] = "client_secret_basic"
    private_key_file: str | None = Field(default=None, description="PEM key for private_key_jwt")
    algorithm: Literal["ES256", "RS256", "EdDSA"] = "ES256"
    scope: str | None = None

    @model_validator(mode="after")
    def _one_way(self) -> "McpAuth":
        if (self.client_secret is None) == (self.private_key_file is None):
            raise ValueError("give client_secret or private_key_file, not both")
        if not self.issuer.startswith(("https://", "http://")):
            raise ValueError("issuer is the authorization server's issuer URL")
        return self


class McpTool(_Strict):
    tool: str | None = None  # the server's name for it, when the agent knows it by another
    secret_args: list[str] = []
    enforced: bool = False  # the server refuses calls without this gateway's capability token
    approval: ApprovalLookup | None = None
    answer: AnswerStatus | None = None
    reconcile: Reconcile | None = None
    first_record: FirstRecord | Literal["same"] | None = None  # `same`: it writes the record that decides


class McpServer(_Strict):
    """An MCP server behind the gateway, over streamable HTTP. Only the tools listed here are
    offered to the agent; the gateway authenticates as itself, never as the agent."""

    url: str
    auth: McpAuth | None = None
    headers: dict[str, str] = {}  # values may be env:NAME, e.g. a static API key instead of OAuth
    forward_headers: list[str] = []
    timeout_s: float = Field(default=30, gt=0, le=300)
    max_calls: int = Field(default=200, ge=1)  # as for an upstream
    # a tool's question to the user may send them to an address (ADR-0069). The server chooses it
    question_links: bool = False
    tools: dict[Name, McpTool] = Field(min_length=1)

    @model_validator(mode="after")
    def _checks(self) -> "McpServer":
        if any(h.lower() in _BANNED_FORWARD for h in self.forward_headers):
            raise ValueError("the agent's credentials are never forwarded upstream (no token passthrough)")
        if self.auth and any(h.lower() == "authorization" for h in self.headers):
            raise ValueError(
                "with auth the gateway sends its own access token: drop the Authorization header"
            )
        return self

    def upstream_name(self, exposed: str) -> str:
        return self.tools[exposed].tool or exposed


class Platform(_Strict):
    url: str
    api_key: str = Field(description="env:NAME holding the gateway key from the platform")
    batch: int = Field(default=200, ge=1, le=500)
    interval_s: float = Field(default=2, gt=0)


class VaultKey(_Strict):
    """An ed25519 key in the transit engine of HashiCorp Vault or OpenBao (ADR-0042)."""

    url: str
    key: str = Field(min_length=1, max_length=128)
    key_version: int = Field(default=1, ge=1)  # a rotated key is another key: register it, then change this
    token: str | None = Field(default=None, description="env:NAME")
    token_file: str | None = None  # kept fresh by the vault's agent; relative to this file
    mount: str = "transit"
    namespace: str | None = None
    ca_file: str | None = None  # PEM, for a certificate of a CA of your own; relative to this file
    allow_http: bool = False

    @model_validator(mode="after")
    def _one_token(self) -> "VaultKey":
        if (self.token is None) == (self.token_file is None):
            raise ValueError("give token or token_file, not both")
        return self


class Signing(_Strict):
    key_id: str
    key_file: str | None = None  # base64 of the 32-byte Ed25519 seed, owner-only permissions
    vault: VaultKey | None = None
    custody: Literal["file", "kms", "tee"] = "file"

    @model_validator(mode="after")
    def _one_key(self) -> "Signing":
        if (self.key_file is None) == (self.vault is None):
            raise ValueError("give key_file or vault, not both")
        return self


class RefusalTest(_Strict):
    """A call to an `enforced` tool that has no effect even where it is taken: an order that does not exist,
    an amount of zero. It is sent once without the gateway's token and once with one."""

    arguments: dict[str, Any]
    headers: dict[str, str] = {}  # as from the agent; those of `forward_headers` go to the upstream
    session: str = Field(default="boundary-test", min_length=1, max_length=256)


class Boundary(_Strict):
    """Trying whether the agent can go around the gateway (ADR-0045): `agentrel-gateway probe`."""

    token: str = Field(description="env:NAME holding the probe's bearer token, which the agent must not have")
    # what the agent must not reach besides the upstreams: a database, the internet ("1.1.1.1:443")
    also: list[Annotated[str, Field(pattern=r"^(\[[0-9a-fA-F:]+\]|[A-Za-z0-9.-]+):[0-9]{1,5}$")]] = Field(
        default=[], max_length=50
    )
    refusals: dict[Name, RefusalTest] = {}


class Metrics(_Strict):
    """`GET /metrics` for Prometheus (ADR-0072). Not for everyone: the agent reaches the gateway too."""

    token: str = Field(description="env:NAME holding the bearer token Prometheus sends")


class GatewayConfig(_Strict):
    gateway_id: Name
    agent: str = Field(description="agent slug or id in the platform: the receipt's act.agent_id")
    mode: Literal["enforce", "log_only"] = "enforce"
    policy: str = Field(description="guardrail policy file (ADR-0015), relative to this file")
    signing: Signing
    spool_dir: str  # this gateway's own: its chain is in it
    # a folder that the gateways of one agent share, so that what a session did counts at each (ADR-0041)
    shared_dir: str | None = None
    # the same in PostgreSQL, for gateways on different machines (ADR-0046): env:NAME of its URL
    shared_db: str | None = None
    # what end users are hashed with in receipts; by default made from the signing key
    user_key: str | None = Field(default=None, description="env:NAME")
    checkpoint_s: float = Field(default=60, gt=0)
    # a session nobody used for this long is forgotten: its facts, identity and counters
    session_idle_s: float = Field(default=3600, gt=0)
    # a request with a larger body is refused (413) before it is read to the end
    max_request_bytes: int = Field(default=5 * 1024 * 1024, gt=0)
    # an answer of a tool with more is not read to the end, and the agent gets a 502 for it
    max_response_bytes: int = Field(default=5 * 1024 * 1024, gt=0)
    # calls at the same time, to all tools together: more are refused at once, and were not made
    max_calls: int = Field(default=500, ge=1)
    # how often calls of unknown outcome are looked up in the system of record (`reconcile`)
    reconcile_s: float = Field(default=30, gt=0)
    # what the capability tokens of critical calls are made with: a file with an Ed25519 seed, of which the
    # backends get the public key, or env:NAME of a key that they share
    token_key_file: str | None = None
    token_key: str | None = Field(default=None, description="env:NAME")
    token_header: str = "X-Gateway-Token"
    platform: Platform | None = None
    agents: list[AgentCredential] = Field(min_length=1)
    subject: SubjectTokens | None = None
    upstreams: dict[str, Upstream] = {}
    tools: dict[str, Route] = {}
    mcp_servers: dict[Name, McpServer] = {}
    # the definitions of the MCP tools a person has read, relative to this file (`agentrel-gateway pin`)
    tool_definitions: str | None = None
    # facts the gateway looks up when the agent has not: {"orders.{order_id}": {tool: lookup_order}}
    facts: dict[str, FactSource] = {}
    # Python hook `module:function(tool, args, result, session)` that records facts and the
    # caller's identity from upstream answers (ADR-0015: facts come from the system of record)
    observer: str | None = None
    boundary: Boundary | None = None
    metrics: Metrics | None = None
    logs: Literal["text", "json"] = "text"
    base_dir: Path = Field(default=Path("."), exclude=True)

    @model_validator(mode="after")
    def _routes_resolve(self) -> "GatewayConfig":
        for name, r in self.tools.items():
            if r.upstream not in self.upstreams:
                raise ValueError(f"tool {name!r}: unknown upstream {r.upstream!r}")
            if r.approval and r.approval.tool not in self.tools:
                raise ValueError(f"tool {name!r}: approval lookup {r.approval.tool!r} is not a route")
        if len({a.credential_id for a in self.agents}) != len(self.agents):
            raise ValueError("credential ids must be different")
        seen = set(self.tools)
        for server_name, server in self.mcp_servers.items():
            for name, t in server.tools.items():
                if name in seen:
                    raise ValueError(f"tool {name!r} of MCP server {server_name!r} is already a tool")
                seen.add(name)
                if t.approval and t.approval.tool not in self.tools:
                    raise ValueError(f"tool {name!r}: approval lookup {t.approval.tool!r} is not a route")
        every: dict[str, Route | McpTool] = {**self.tools}
        for server in self.mcp_servers.values():
            every |= server.tools
        for name, spec in every.items():
            if spec.first_record is not None and not (spec.reconcile and spec.reconcile.decides):
                raise ValueError(
                    f"tool {name!r}: `first_record` is read when another record decides that the work was "
                    "not done: it needs `reconcile` with `decides: true`"
                )
            if spec.reconcile is None:
                continue
            if spec.answer is not None and not spec.reconcile.follows:
                raise ValueError(
                    f"tool {name!r}: with `answer`, reconcile needs `status`, or a record that is there "
                    "would mean done"
                )
            for look in (spec.reconcile, spec.first_record):
                if isinstance(look, _Lookup):
                    self._can_be_asked(name, spec, look, every)
            if spec.reconcile.status_code is not None and isinstance(every[spec.reconcile.tool], McpTool):
                raise ValueError(f"tool {name!r}: the MCP tool {spec.reconcile.tool!r} has no `status_code`")
            first = spec.first_record
            if isinstance(first, FirstRecord) and self._asks(first) == self._asks(spec.reconcile):
                raise ValueError(
                    f"tool {name!r}: `first_record` asks for the same as `reconcile`, and one record that is "
                    "read twice is not two: say `first_record: same`"
                )
        if self.subject is not None and (no := [a.credential_id for a in self.agents if not a.actor]):
            # a token issued to one agent must not be taken from another
            raise ValueError(f"with `subject`, every agent needs its `actor`: {', '.join(no)}")
        for path, source in self.facts.items():
            route = self.tools.get(source.tool)
            if source.tool not in seen or (route is not None and route.method != "GET"):
                raise ValueError(f"fact {path!r}: {source.tool!r} is not a GET route or an MCP tool")
            within = [p for p in self.facts if p.startswith(path + ".")]
            if within and "before_change" in {self.facts[p].refresh for p in (path, *within)}:
                raise ValueError(
                    f"facts {path!r} and {within[0]!r}: with `refresh`, one source for each fact"
                )
        if self.token_key is not None and self.token_key_file is not None:
            raise ValueError("give token_key or token_key_file, not both")
        if self.shared_dir and self.path(self.shared_dir).resolve() == self.path(self.spool_dir).resolve():
            raise ValueError("shared_dir is for every gateway, spool_dir for this one: give two folders")
        if self.shared_db is not None and self.shared_dir is not None:
            raise ValueError("sessions are shared in one place: give shared_dir or shared_db, not both")
        if self.shares and self.user_key is None:
            raise ValueError("gateways that share sessions need the same `user_key` to know a user again")
        if self.signing.vault is not None and self.user_key is None:
            raise ValueError("a key in a vault cannot hash end users too: give `user_key`")
        if self.facts and self.observer is None:
            raise ValueError("facts are read from answers by the `observer`, and there is none")
        if self.tool_definitions is not None and not self.mcp_servers:
            raise ValueError("tool_definitions is for the tools of mcp_servers, and there are none")
        for name in self.boundary.refusals if self.boundary else ():
            tool = self.tools.get(name) or next(
                (s.tools[name] for s in self.mcp_servers.values() if name in s.tools), None
            )
            if tool is None or not tool.enforced:
                raise ValueError(f"boundary.refusals: {name!r} is not a tool with `enforced: true`")
            if self.token_key is None and self.token_key_file is None:
                raise ValueError("boundary.refusals needs the key tokens are made with")
        if not seen:
            raise ValueError("configure at least one tool (tools or mcp_servers)")
        return self

    @staticmethod
    def _can_be_asked(
        name: str, spec: Route | McpTool, look: _Lookup, every: Mapping[str, Route | McpTool]
    ) -> None:
        if look.tool not in every or look.tool == name:
            raise ValueError(f"tool {name!r}: {look.what} lookup {look.tool!r} is not another tool")
        if secret := {*look.args.values(), *look.asked} & set(spec.secret_args):
            # their values would be kept on disk until the call is reconciled
            raise ValueError(f"tool {name!r}: {look.what} cannot use secret arguments {sorted(secret)}")
        given = {*look.args, *look.args_from_answer}
        if isinstance(lookup := every[look.tool], Route):
            in_path = set(PLACEHOLDER.findall(lookup.path))
            unused = given - in_path - set(lookup.query.values())
            if (unused and lookup.body != "arguments") or in_path - given:
                # a value the route does not pass on asks for nothing: it would find what others did
                raise ValueError(
                    f"tool {name!r}: {look.what} gives {sorted(given)}, and the route "
                    f"{look.tool!r} takes {sorted(in_path | set(lookup.query.values()))}"
                )
        from_headers = [w for w in look.args_from_answer.values() if w.startswith(HEADER)]
        if from_headers and isinstance(spec, McpTool):
            raise ValueError(f"tool {name!r}: the answer of an MCP tool has no {from_headers[0]!r}")

    def _asks(self, look: _Lookup) -> tuple[Any, ...]:
        """What a lookup asks for, whatever the tool and its arguments are called here: the same twice is one
        record."""
        given = {**look.args, **{p: f"the answer's {w}" for p, w in look.args_from_answer.items()}}
        if (route := self.tools.get(look.tool)) is None:
            server = next(s for s in self.mcp_servers.values() if look.tool in s.tools)
            return server.url, server.tools[look.tool].tool or look.tool, sorted(given.items())
        path = PLACEHOLDER.sub(lambda m: f"{{{given[m[1]]}}}", route.path)
        query = sorted((q, given[a]) for q, a in route.query.items() if a in given)
        body = sorted(given.items()) if route.body == "arguments" else []
        return self.upstreams[route.upstream].url, route.method, path, query, body

    @property
    def shares(self) -> bool:
        """Whether other gateways use the same sessions."""
        return self.shared_dir is not None or self.shared_db is not None

    @property
    def looked_up(self) -> list[Reconcile]:
        """How the calls of the tools are looked up, for each tool that says it."""
        tools: list[Route | McpTool] = [*self.tools.values()]
        for server in self.mcp_servers.values():
            tools += server.tools.values()
        return [t.reconcile for t in tools if t.reconcile is not None]

    def path(self, value: str) -> Path:
        p = Path(value)
        return p if p.is_absolute() else self.base_dir / p


def load_config(path: str | Path, overrides: dict[str, Any] | None = None) -> GatewayConfig:
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    raw.update(overrides or {})
    try:
        return GatewayConfig.model_validate({**raw, "base_dir": path.parent.resolve()})
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
