"""The gateway in front of a backend with real HTTPS: a server on a socket, certificates of an authority made
here. The trusted certificates are read once for all calls, and each connection is still checked."""

import contextlib
import json
import socket
import threading
import time
from datetime import UTC, datetime, timedelta
from ipaddress import ip_address

import pytest
import uvicorn
import yaml
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.service import _trusted
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from cs_demo import backend as cs_backend

from tests.unit.test_gateway import CONFIG, call, run
from tests.unit.test_gateway_mcp import Wire, env, helpdesk  # noqa: F401 - fixtures
from tests.unit.test_gateway_refresh import BOTH, FRESH, elsewhere, last, looked_up, refund, refunded, start


class Authority:
    def __init__(self, name: str):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        self.cert = self._sign(self.name, self.key, [], ca=True)

    def _sign(self, subject, key, names, ca=False, days=1):
        now = datetime.now(UTC)
        b = x509.CertificateBuilder(self.name, subject, key.public_key(), x509.random_serial_number())
        b = b.not_valid_before(now - timedelta(days=3)).not_valid_after(now + timedelta(days=days))
        b = b.add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
        b = b.add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        issuer = x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key())
        b = b.add_extension(issuer, critical=False)
        if ca:
            usage = dict.fromkeys(
                ("digital_signature", "content_commitment", "key_encipherment", "data_encipherment",
                 "key_agreement", "encipher_only", "decipher_only"), False)  # fmt: skip
            b = b.add_extension(x509.KeyUsage(**usage, key_cert_sign=True, crl_sign=True), critical=True)
        if names:
            b = b.add_extension(x509.SubjectAlternativeName(names), critical=False)
        return b.sign(self.key, hashes.SHA256())

    def server(self, d, names=None, days=1) -> dict:
        """The files of a certificate for this machine, or for `names`."""
        key = ec.generate_private_key(ec.SECP256R1())
        names = names or [x509.IPAddress(ip_address("127.0.0.1"))]
        cert = self._sign(x509.Name([]), key, names, days=days)
        pem, kind = serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8
        files = {
            "ssl_certfile": d / f"{cert.serial_number}.crt",
            "ssl_keyfile": d / f"{cert.serial_number}.key",
        }
        files["ssl_certfile"].write_bytes(cert.public_bytes(pem))
        files["ssl_keyfile"].write_bytes(key.private_bytes(pem, kind, serialization.NoEncryption()))
        return {k: str(v) for k, v in files.items()}


@contextlib.contextmanager
def serving(port: int, files: dict):
    """The demo backend over HTTPS. Gives the paths that were asked for."""
    asked: list[str] = []

    async def app(scope, receive, send):
        if scope["type"] == "http":
            asked.append(f"{scope['method']} {scope['path']}")
        await cs_backend.app(scope, receive, send)

    config = uvicorn.Config(app, port=port, log_level="critical", lifespan="off", **files)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    until = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < until, "the server did not start"
        time.sleep(0.01)
    try:
        yield asked
    finally:
        server.should_exit = True
        thread.join(10)


@pytest.fixture
def ours(env, monkeypatch):  # noqa: F811
    ca = Authority("the authority of this test")
    (env["dir"] / "ca.pem").write_bytes(ca.cert.public_bytes(serialization.Encoding.PEM))
    monkeypatch.setenv("SSL_CERT_FILE", str(env["dir"] / "ca.pem"))
    _trusted.cache_clear()
    yield ca
    _trusted.cache_clear()


@pytest.fixture
def port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def gateway(env, port: int) -> ToolGateway:  # noqa: F811
    upstreams = yaml.safe_load(CONFIG.read_text())["upstreams"]
    upstreams["backend"]["url"] = f"https://127.0.0.1:{port}"
    own = {
        "signing": {"key_id": "cs-gateway/1", "key_file": str(env["dir"] / "gateway.key")},
        "spool_dir": str(env["dir"] / "spool"),
        "upstreams": upstreams,
        "facts": FRESH,
    }
    return ToolGateway(load_config(CONFIG, own), mcp_transport=Wire())


@run
async def test_a_refund_is_decided_anew_over_https(env, ours, port):  # noqa: F811
    with serving(port, ours.server(env["dir"])) as asked:
        gw = gateway(env, port)
        await start(gw, "tls-1")
        await elsewhere("tls-1")
        assert (await call(gw, "tls-1", "execute_refund", refund())).status == 403
        assert "exceeds the refundable remainder" in last(gw)["reason"] and looked_up(gw) == BOTH
        assert "POST /tools/refunds" not in asked
        a = await call(gw, "tls-1", "execute_refund", refund(200.0, "idem-0002"))
        assert a.status == 200 and asked[-1] == "POST /tools/refunds"
        again = await call(gw, "tls-1", "execute_refund", refund(200.0, "idem-0002"))
        assert json.loads(again.body)["duplicate"] is True and await refunded("tls-1") == 1200.0


@pytest.mark.parametrize("wrong", ["a stranger's authority", "another name", "expired"])
@run
async def test_a_server_that_cannot_prove_itself_gets_nothing(env, ours, port, wrong):  # noqa: F811
    files = {
        "a stranger's authority": lambda: Authority("a stranger").server(env["dir"]),
        "another name": lambda: ours.server(env["dir"], [x509.DNSName("backend.example")]),
        "expired": lambda: ours.server(env["dir"], days=-1),
    }[wrong]()
    with serving(port, ours.server(env["dir"])):
        gw = gateway(env, port)
        await start(gw, "tls-2")
        assert last(gw)["upstream"]["status"] == 200
    # in the middle of the session somebody else answers at the address of the backend
    with serving(port, files) as asked:
        assert (await call(gw, "tls-2", "execute_refund", refund())).status == 403
        assert last(gw)["facts_read"][0] == {
            "tool": "lookup_order",
            "status": None,
            "result_digest": None,
            "attestation": None,
        }
        assert (await call(gw, "tls-2", "lookup_order", {"order_id": "ORD-100"})).status == 502
        assert asked == [] and await refunded("tls-2") == 0


@run
async def test_a_backend_that_went_away_does_not_leave_its_old_facts(env, ours, port):  # noqa: F811
    with serving(port, ours.server(env["dir"])):
        gw = gateway(env, port)
        await start(gw, "tls-3")
    assert (await call(gw, "tls-3", "execute_refund", refund())).status == 403
    with serving(port, ours.server(env["dir"])):  # back, with a new certificate
        assert (await call(gw, "tls-3", "execute_refund", refund())).status == 200
    assert await refunded("tls-3") == 1000.0
