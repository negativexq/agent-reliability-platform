"""Routes httpx requests to the in-process demo apps by port (no sockets needed)."""

import asyncio

import httpx
from cs_demo import agent as cs_agent
from cs_demo import backend as cs_backend
from sdk_demo import agent as sdk_agent

AGENT_URL = "http://localhost:8100"
BACKEND_URL = "http://localhost:8101"
SDK_URL = "http://localhost:8200"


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


class DemoRouter(httpx.AsyncBaseTransport):
    def __init__(self) -> None:
        self._agent = httpx.ASGITransport(app=cs_agent.app)
        self._backend = TimeoutASGITransport(app=cs_backend.app)
        self._sdk = httpx.ASGITransport(app=sdk_agent.app)
        cs_agent.set_backend_transport(self._backend)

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
