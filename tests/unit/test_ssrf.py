"""The outbound guard holds at connect time, not only when the URL is checked (DNS rebinding)."""

import asyncio
import socket
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import pytest
from agentrel_api.modules.integrations import ssrf

REAL_GETADDRINFO = socket.getaddrinfo


def _answers(monkeypatch, *ips):
    """Fake DNS for *.test: each lookup returns the next address (the last one repeats)."""
    seq = list(ips)

    def fake(host, port, *a, **kw):
        if not str(host).endswith(".test"):
            return REAL_GETADDRINFO(host, port, *a, **kw)
        ip = seq.pop(0) if len(seq) > 1 else seq[0]
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(socket, "getaddrinfo", fake)


def test_rebinding_after_the_check_is_refused_at_connect(monkeypatch):
    # the check sees a public address; the connection would go to the metadata service
    _answers(monkeypatch, "93.184.216.34", "169.254.169.254")
    url = "http://rebind.test/hook"
    ssrf.check_url(url, allowlist=["rebind.test"])
    with httpx.Client(transport=ssrf.guarded_transport()) as c, pytest.raises(httpx.ConnectError) as e:
        c.get(url)
    assert "169.254.169.254" in str(e.value)


def test_rebinding_is_refused_by_the_async_transport_too(monkeypatch):
    _answers(monkeypatch, "93.184.216.34", "169.254.169.254")
    ssrf.check_url("http://rebind.test/", allowlist=["rebind.test"])

    async def go():
        async with httpx.AsyncClient(transport=ssrf.guarded_async_transport()) as c:
            await c.get("http://rebind.test/")

    with pytest.raises(httpx.ConnectError, match="forbidden"):
        asyncio.run(go())


def test_the_connection_goes_to_the_address_that_was_checked(monkeypatch):
    seen = {}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            seen["host"] = self.headers["Host"]
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    _answers(monkeypatch, "127.0.0.1")
    try:
        with httpx.Client(transport=ssrf.guarded_transport()) as c:
            r = c.get(f"http://pinned.test:{srv.server_port}/")
    finally:
        srv.server_close()
    assert r.status_code == 204 and seen["host"] == f"pinned.test:{srv.server_port}"
