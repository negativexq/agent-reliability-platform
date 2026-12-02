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


@pytest.mark.parametrize("asynchronous", [False, True])
def test_a_host_with_several_addresses_reaches_the_one_that_listens(monkeypatch, asynchronous):
    # `localhost` resolves to ::1 first, and a service bound to 0.0.0.0 listens on IPv4 only
    # (the CI demo backend). Pinning only the first answer refused every call to it.
    class H(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self.send_response(204)
            self.end_headers()

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.handle_request, daemon=True).start()
    port = srv.server_port

    def fake(host, p, *a, **kw):
        if host != "dual.test":
            return REAL_GETADDRINFO(host, p, *a, **kw)
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", p, 0, 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", p)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    url = f"http://dual.test:{port}/"
    try:
        if asynchronous:

            async def go():
                async with httpx.AsyncClient(transport=ssrf.guarded_async_transport()) as c:
                    return await c.get(url)

            r = asyncio.run(go())
        else:
            with httpx.Client(transport=ssrf.guarded_transport()) as c:
                r = c.get(url)
    finally:
        srv.server_close()
    assert r.status_code == 204


def test_every_address_is_checked_before_any_is_tried(monkeypatch):
    def fake(host, p, *a, **kw):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", p)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", p)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", fake)
    with httpx.Client(transport=ssrf.guarded_transport()) as c, pytest.raises(httpx.ConnectError) as e:
        c.get("http://mixed.test:9/")
    assert "169.254.169.254" in str(e.value)
