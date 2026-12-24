"""Routes httpx requests to the in-process demo apps by port (no sockets needed)."""

import asyncio
import re
import tempfile
from pathlib import Path

import httpx
import httpx2
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.app import create_app
from agentrel_gateway.service import write_signing_key
from cs_demo import agent as cs_agent
from cs_demo import backend as cs_backend
from sdk_demo import agent as sdk_agent

AGENT_URL = "http://localhost:8100"
BACKEND_URL = "http://localhost:8101"
SDK_URL = "http://localhost:8200"
GATEWAY_CONFIG = Path(__file__).parents[2] / "examples/customer-service/gateway/gateway.yaml"


def demo_gateway(backend: httpx.AsyncBaseTransport) -> ToolGateway:
    """The demo's standalone tool gateway (ADR-0021) with a fresh key and spool."""
    tmp = Path(tempfile.mkdtemp(prefix="agentrel-gw-"))
    write_signing_key(tmp / "gateway.key")
    cfg = load_config(
        GATEWAY_CONFIG,
        {
            "signing": {"key_id": "cs-gateway/1", "key_file": str(tmp / "gateway.key")},
            "spool_dir": str(tmp / "spool"),
        },
    )
    # the helpdesk MCP server is part of the backend app
    return ToolGateway(
        cfg,
        upstream_transport=backend,
        mcp_transport=httpx2.ASGITransport(app=cs_backend.app),
        subject_transport=backend,  # and so is the login
    )


class TimeoutASGITransport(httpx.ASGITransport):
    """ASGITransport ignores client timeouts; real sockets don't. Enforce the read timeout so
    timeout faults behave in-process as they do over the network."""

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        timeout = (request.extensions.get("timeout") or {}).get("read")
        if timeout is None:
            return await super().handle_async_request(request)
        try:
            return await asyncio.wait_for(super().handle_async_request(request), timeout)
        except TimeoutError as exc:
            raise httpx.ReadTimeout("read timed out", request=request) from exc


class _ShipOnClose(httpx.AsyncBaseTransport):
    """The demo gateway's HTTP face. When it is registered with the platform, it sends its
    spool as each session is closed (in place of its 2-second background loop)."""

    def __init__(self, gateway: ToolGateway) -> None:
        self.gateway = gateway
        self.inner = httpx.ASGITransport(app=create_app(gateway, background=False))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self.inner.handle_async_request(request)
        if request.url.path.endswith("/close") and self.gateway.config.platform is not None:
            await self.gateway.ship()
        return response


def register_demo_gateway(api, router: "DemoRouter") -> dict:
    """Registers the in-process demo gateway in the platform and points its shipping at the
    in-process API, so receipts of 4.3.0 executions arrive as each turn ends."""
    from agentrel_api.main import app as api_app
    from agentrel_gateway.config import Platform
    from agentrel_gateway.service import load_signing_key
    from agentrel_guardrails import receipts as rc

    gw = router.gateway
    key = load_signing_key(gw.config.path(gw.config.signing.key_file))
    reg = api.post(
        "/gateways",
        {
            "name": gw.config.gateway_id,
            "agent": "customer-service",
            "keys": [
                {"key_id": gw.config.signing.key_id, "public_key": rc.public_key_b64(key), "custody": "file"}
            ],
        },
    )
    gw.config.platform = Platform(url="http://platform", api_key="(in process)")
    gw.platform_key, gw.platform_transport = reg["api_key"], httpx.ASGITransport(app=api_app)
    return reg


class DemoRouter(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self._agent = httpx.ASGITransport(app=cs_agent.app)
        self._backend = TimeoutASGITransport(app=cs_backend.app)
        self._sdk = httpx.ASGITransport(app=sdk_agent.app)
        self.gateway = demo_gateway(self._backend)
        cs_agent.set_backend_transport(self._backend)
        cs_agent.set_gateway_transport(_ShipOnClose(self.gateway))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        port = request.url.port or 80
        # 18100-18199: endpoints of in-memory deployments (tests/support/deploy.py)
        is_agent = port == 8100 or 18100 <= port < 18200
        target = self._agent if is_agent else self._sdk if port == 8200 else self._backend
        return await target.handle_async_request(request)


def adapter_config(variant: str = "v1") -> dict:
    return {
        "type": "http",
        "endpoint": f"{AGENT_URL}/invoke",
        "request_template": {
            "message": "{{request.message}}",
            "session_id": "{{session.id}}",
            "variant": "{{config.variant}}",
        },
        "response_mapping": {"output": "message", "spans": "trace.spans"},
        "health_check": {"url": f"{AGENT_URL}/health"},
        "state": {
            "reset": {
                "url": f"{BACKEND_URL}/sandboxes/{{{{session.id}}}}/reset",
                "method": "POST",
                "body_template": {"fixture": "{{fixture}}"},
            },
            "snapshot": {"url": f"{BACKEND_URL}/sandboxes/{{{{session.id}}}}/state"},
        },
    }


CHAOS_TARGETS = [
    "refund-service",
    "order-service",
    "approval-service",
    "customer-service",
    "policy-service",
    "escalation-service",
]


def chaos_adapter_config(variant: str = "v4-resilient") -> dict:
    cfg = adapter_config(variant)
    cfg["request_template"]["overrides"] = "{{config.overrides}}"
    cfg["retry"] = {"max_attempts": 2, "retry_on_status": [502, 503, 504], "backoff_seconds": 0}
    cfg["faults"] = {
        "install": {
            "url": f"{BACKEND_URL}/sandboxes/{{{{session.id}}}}/faults",
            "method": "POST",
            "body_template": {"faults": "{{faults}}"},
        },
        "log": {"url": f"{BACKEND_URL}/sandboxes/{{{{session.id}}}}/faults"},
        "targets": CHAOS_TARGETS,
    }
    return cfg


class Once:
    """The API for `demo.setup`, with scenarios that say to run once. A run that repeats a test less often
    than it says is not what a reviewer read, and three times each is slow where repeats are not the point."""

    def __init__(self, api):
        self._api = api

    def __getattr__(self, name):
        return getattr(self._api, name)

    def put(self, path, body=None, **kw):
        if path == "/scenarios" and body:
            body = {**body, "yaml": re.sub(r"\brepeat: *\d+", "repeat: 1", body["yaml"])}
        return self._api.put(path, body, **kw)
