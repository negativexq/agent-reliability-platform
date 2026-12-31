"""ADR-0042: a signing key that stays in a vault, and a gateway that signs with it."""

import asyncio
import ipaddress
import json
import ssl
import threading
import time
from datetime import UTC, datetime, timedelta

import httpx
import pytest
import yaml
from agentrel_gateway import __main__ as cli
from agentrel_gateway.config import ConfigError
from agentrel_guardrails import receipts as rc
from agentrel_guardrails import vault as v
from agentrel_guardrails.vault import SignerUnavailable, VaultSigner
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
from cryptography.x509.oid import NameOID

from tests.support.vault import FakeVault
from tests.support.waits import soon
from tests.unit.test_gateway import AUTH, CONFIG, call, reset, run
from tests.unit.test_gateway_accepted import Bank, later
from tests.unit.test_gateway_already_done import with_status
from tests.unit.test_gateway_mcp import env, helpdesk, make  # noqa: F401 - fixtures
from tests.unit.test_gateway_refresh import refund, refunded, start


@pytest.fixture
def vault(monkeypatch):
    monkeypatch.setattr(v.time, "sleep", lambda s: None)
    fake = FakeVault()
    yield fake
    fake.stop()


def own_ca(folder):
    """A CA file, and what a server at 127.0.0.1 needs for a certificate of that CA."""
    now = datetime.now(UTC)
    ca_key, key = (ec.generate_private_key(ec.SECP256R1()) for _ in range(2))
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "own CA")])

    def cert(name, public, *extensions):
        b = x509.CertificateBuilder().issuer_name(issuer).public_key(public)
        b = b.subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]))
        b = b.serial_number(x509.random_serial_number())
        b = b.not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(hours=1))
        for e in extensions:
            b = b.add_extension(e, critical=isinstance(e, x509.BasicConstraints))
        return b.sign(ca_key, hashes.SHA256()).public_bytes(Encoding.PEM)

    here = x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
    subject = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    authority = x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key())
    may_sign = x509.KeyUsage(False, False, False, False, False, True, True, False, False)
    basic = x509.BasicConstraints(ca=True, path_length=None)
    (folder / "ca.pem").write_bytes(cert("own CA", ca_key.public_key(), basic, subject, may_sign))
    private = key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    (folder / "server.pem").write_bytes(private + cert("vault", key.public_key(), here, authority))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(folder / "server.pem")
    return folder / "ca.pem", context


def signer(vault, **kw) -> VaultSigner:
    return VaultSigner(vault.url, "gw", **{"token": vault.token, **kw})


# ------------------------------------------------------------------ the signer


def test_it_signs_what_the_public_key_verifies(vault):
    s = signer(vault)
    s.public_key().verify(s.sign(b"receipt"), b"receipt")
    big = b"x" * 200_000  # a receipt can be larger than what AWS KMS takes
    s.public_key().verify(s.sign(big), big)
    assert rc.public_key_b64(s) == rc.public_key_b64(vault.keys[1])


def test_an_envelope_signed_there_is_the_one_a_key_here_makes(vault):
    """Ed25519 signatures are the same each time, so the platform cannot tell where the key is."""
    chain = [rc.ReceiptChain("g", "g/1", k) for k in (signer(vault), vault.keys[1])]
    at = datetime(2026, 12, 23, tzinfo=UTC)
    assert chain[0].checkpoint(at=at) == chain[1].checkpoint(at=at)


def test_a_public_key_in_pem_is_read_too(vault):
    pem = vault.keys[1].public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
    vault.meta = {"keys": {"1": {"public_key": pem}}}
    assert rc.public_key_b64(signer(vault)) == rc.public_key_b64(vault.keys[1])


def test_a_rotated_key_is_used_only_once_it_is_named(vault):
    vault.keys[2] = Ed25519PrivateKey.generate()
    assert rc.public_key_b64(signer(vault)) == rc.public_key_b64(vault.keys[1])
    assert rc.public_key_b64(signer(vault, key_version=2)) == rc.public_key_b64(vault.keys[2])


@pytest.mark.parametrize(
    ("meta", "said"),
    [
        ({"type": "aes256-gcm96"}, "need ed25519"),
        ({"exportable": True}, "can give this key out"),
        ({"allow_plaintext_backup": True}, "can give this key out"),
        ({"derived": True, "keys": {"1": {"public_key": ""}}}, "no single public key"),
        ({"min_encryption_version": 2}, "version 1 of the vault's key is retired .min_encryption_version 2"),
        ({"min_decryption_version": 2, "keys": {"2": {"public_key": "x"}}}, "version 1 .* is retired"),
        ({"keys": {"2": {"public_key": "x"}}}, "no version 1"),
        ({"keys": {"1": 1766448000}}, "no version 1"),  # as symmetric keys are listed
    ],
)
def test_a_key_that_cannot_be_the_one_is_refused(vault, meta, said):
    vault.meta = meta
    with pytest.raises(ValueError, match=said):
        signer(vault)


def test_a_wrong_signature_is_no_signature(vault):
    s = signer(vault)
    vault.keys[1] = Ed25519PrivateKey.generate()
    with pytest.raises(SignerUnavailable, match="not one of version 1"):
        s.sign(b"receipt")
    for answer in (
        {"data": {"signature": "vault:v2:AAAA"}},
        {"data": {"signature": "nonsense"}},
        {"data": {}},
        {"data": None},
        {"errors": []},
    ):
        vault.fail = [answer]
        with pytest.raises(SignerUnavailable):
            s.sign(b"receipt")
    with pytest.raises(SignerUnavailable):  # another key's public half: found at the start
        vault.meta = {"keys": {"1": {"public_key": rc.public_key_b64(Ed25519PrivateKey.generate())}}}
        signer(vault)


def test_a_short_outage_is_waited_out_and_a_no_is_final(vault):
    s = signer(vault)
    vault.fail = [503, "hang up"]
    s.sign(b"receipt")
    vault.seen.clear()
    vault.fail = [500, 429, 503]
    with pytest.raises(SignerUnavailable, match="answered 503"):
        s.sign(b"receipt")
    assert len(vault.seen) == 3
    vault.fail, vault.token = [], "s.another"
    vault.seen.clear()
    with pytest.raises(SignerUnavailable, match="refused .403.") as exc:
        s.sign(b"receipt")
    assert len(vault.seen) == 1 and "permission denied" not in str(exc.value)


def test_the_token_goes_to_the_vault_and_nowhere_else(vault):
    s = signer(vault, namespace="team-a")
    assert vault.seen[-1][2]["X-Vault-Namespace"] == "team-a"
    other = FakeVault()
    try:
        vault.fail = [(307, {"Location": f"{other.url}/v1/transit/sign/gw"})]
        with pytest.raises(SignerUnavailable) as exc:
            s.sign(b"receipt")
        assert vault.token not in str(exc.value)
        vault.fail = [(302, {"Location": f"{other.url}/v1/transit/keys/gw"})]
        with pytest.raises(SignerUnavailable):
            signer(vault)
        assert other.seen == []
    finally:
        other.stop()
    for url in ("http://vault.example", "ftp://localhost", "vault"):
        with pytest.raises(ValueError, match="must be https"):
            VaultSigner(url, "gw", token="x")
    with pytest.raises(ValueError, match="not both"):
        VaultSigner(vault.url, "gw")


def test_a_vault_with_a_certificate_of_ones_own_ca(monkeypatch, tmp_path):
    asked = []
    monkeypatch.setattr(v.time, "sleep", asked.append)
    ca, server = own_ca(tmp_path)
    fake = FakeVault(tls=server)
    try:
        s = signer(fake, ca_file=ca)
        s.public_key().verify(s.sign(b"receipt"), b"receipt")
        fake.seen.clear()
        with pytest.raises(SignerUnavailable, match="certificate is not trusted .*ca_file"):
            signer(fake)
        assert fake.seen == [] and asked == []  # the token was not sent, and it was not asked again
        with pytest.raises(SignerUnavailable, match="not trusted"):  # the right CA, another host
            VaultSigner(fake.url.replace("127.0.0.1", "localhost"), "gw", token="x", ca_file=ca)
        for bad in (tmp_path / "none.pem", tmp_path / "empty.pem"):
            (tmp_path / "empty.pem").write_text("")
            with pytest.raises(ValueError, match="CA file .* cannot be read"):
                signer(fake, ca_file=bad)
    finally:
        fake.stop()


def test_a_renewed_token_file_is_read_again(vault, tmp_path):
    f = tmp_path / "token"
    f.write_text(vault.token + "\n")
    s = VaultSigner(vault.url, "gw", token_file=f)
    vault.token = "s.renewed"
    with pytest.raises(SignerUnavailable):
        s.sign(b"receipt")
    f.write_text("s.renewed")
    s.sign(b"receipt")
    f.unlink()
    with pytest.raises(SignerUnavailable):
        s.sign(b"receipt")


# ------------------------------------------------------------------ the gateway


@pytest.fixture
def with_vault(env, vault, monkeypatch):  # noqa: F811
    monkeypatch.setenv("VAULT_TOKEN", vault.token)
    monkeypatch.setenv("CS_USER_KEY", "a-key-for-end-users")
    signing = {"key_id": "cs-gateway/1", "custody": "kms", "vault": {"url": vault.url, "key": "gw"}}
    signing["vault"]["token"] = "env:VAULT_TOKEN"
    return lambda **kw: make(env, **{"signing": signing, "user_key": "env:CS_USER_KEY", **kw})[0]


def opened(gw, vault) -> list:
    key = {"cs-gateway/1": vault.keys[1].public_key()}
    return [rc.open_envelope(r.envelope, key) for r in gw.spool.pending(1000)[0]]


def linked(got: list) -> bool:
    calls = [o.payload for o in got if o.payload.get("seq") and "tool" in o.payload]
    return [p["seq"] for p in calls] == list(range(1, len(calls) + 1))


@run
async def test_calls_at_the_same_time_make_one_chain(with_vault, vault):
    gw = with_vault()
    await reset("v-1")
    got = await asyncio.gather(*(call(gw, "v-1", "get_session") for _ in range(12)))
    assert [a.status for a in got] == [200] * 12
    receipts = opened(gw, vault)
    assert len(receipts) == 12 and linked(receipts)
    assert not list(gw.spool.dir.glob("*.key"))


@run
async def test_the_other_calls_go_on_while_one_waits_for_its_signature(with_vault, vault, monkeypatch):
    gw = with_vault()
    release = threading.Event()
    real = gw.chain.key.sign
    monkeypatch.setattr(gw.chain.key, "sign", lambda data: (release.wait(5), real(data))[1])
    await reset("v-2")
    waiting = asyncio.create_task(call(gw, "v-2", "get_session"))
    began = time.monotonic()
    for _ in range(20):
        await asyncio.sleep(0.005)
    assert time.monotonic() - began < 1 and not waiting.done()
    release.set()
    assert (await waiting).status == 200


@run
async def test_a_call_given_up_while_it_is_signed_leaves_the_chain_whole(with_vault, vault, monkeypatch):
    gw = with_vault()
    began, release = threading.Event(), threading.Event()
    real = gw.chain.key.sign

    def slow(data):
        began.set()
        release.wait(5)
        return real(data)

    monkeypatch.setattr(gw.chain.key, "sign", slow)
    await reset("v-3")
    task = asyncio.create_task(call(gw, "v-3", "get_session"))
    while not began.is_set():
        await asyncio.sleep(0.005)
    task.cancel()
    await asyncio.sleep(0.02)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert gw.chain.seq == 0
    assert (await call(gw, "v-3", "get_session")).status == 200
    assert linked(opened(gw, vault)) and len(opened(gw, vault)) == 1


VERIFY = {"customer_id": "C-1001", "code": "4321"}


def code(a) -> str:
    return json.loads(a.body)["error"]["code"]


@run
async def test_a_call_made_while_the_vault_goes_away_is_signed_when_it_is_back(with_vault, vault):
    gw = with_vault()
    await reset("v-4")
    assert (await call(gw, "v-4", "get_session")).status == 200
    vault.fail = [503] * 6
    a = await call(gw, "v-4", "verify_customer", VERIFY)
    assert (a.status, code(a)) == (503, "signer_unavailable") and "the call was sent" in a.body.decode()
    assert gw.health()["status"] == "no_signer" and gw.health()["unsigned"] == 1 and gw.chain.seq == 1
    sent = len(gw.upstream_transport.requests)
    assert (await call(gw, "v-4", "get_session")).status == 503  # and nothing else goes out meanwhile
    await gw.ask_signer_again()  # still away
    assert gw.health()["unsigned"] == 1 and len(gw.upstream_transport.requests) == sent
    assert len(gw.intents.pending()) == 1  # a stop now would not lose it either

    await gw.ask_signer_again()
    assert (gw.health()["status"], gw.health()["unsigned"]) == ("ok", 0) and not gw.intents.pending()
    late = opened(gw, vault)[1].payload
    # with what really came of it, and not "outcome unknown"
    assert late["tool"] == "verify_customer" and late["upstream"]["status"] == 200
    assert "unknown" not in late["upstream"] and "after the call: there was no signature" in late["reason"]
    assert (await call(gw, "v-4", "get_session")).status == 200
    closed = json.loads((await gw.close("v-4", AUTH)).body)
    assert closed["calls"] == 3  # the late one counts


@run
async def test_work_the_tool_only_accepted_is_followed_once_the_vault_is_back(with_vault, vault):
    gw = with_vault(tools=with_status())
    await start(gw, "v-5")
    bank = Bank(gw, later())
    bank.status = "completed"
    vault.fail = [503] * 3
    a = await call(gw, "v-5", "execute_refund", refund())
    assert (a.status, code(a)) == (503, "signer_unavailable")
    assert (await gw.reconcile())["committed"] == 0 and gw.health()["unresolved"] == 1
    await gw.ask_signer_again()
    assert (await gw.reconcile())["committed"] == 1
    sent, decided = (o.payload for o in opened(gw, vault) if o.payload.get("tool") == "execute_refund")
    assert sent["upstream"]["status"] == 202 and sent["upstream"]["unknown"] is True
    assert decided["reconciles"] == sent["receipt_id"] and decided["seq"] > sent["seq"]


@run
async def test_a_stop_while_receipts_wait_loses_none(with_vault, vault):
    gw = with_vault()
    await reset("v-6")
    assert (await call(gw, "v-6", "get_session")).status == 200
    vault.fail = [503] * 3
    assert (await call(gw, "v-6", "verify_customer", VERIFY)).status == 503
    again = with_vault()  # the vault is back, and the first process is gone
    got = [o.payload for o in opened(again, vault)]
    (lost,) = [p for p in got if p.get("tool") == "verify_customer"]
    assert lost["upstream"]["unknown"] is True and again.health()["status"] == "ok"


def all_under_way(gw, n: int) -> None:
    """No call gets its answer before all of them are out. Otherwise the first can be back, and the gateway
    have stopped, before the last has left."""
    inner, out = gw.upstream_transport.inner, asyncio.Barrier(n)

    class Together(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            await soon(out.wait())
            return await inner.handle_async_request(request)

    gw.upstream_transport.inner = Together()


@run
async def test_every_call_under_way_when_the_vault_goes_away_is_signed(with_vault, vault, monkeypatch):
    gw = with_vault()
    await reset("v-7")
    away = threading.Event()
    away.set()
    real = gw.chain.key.sign

    def sign(data):
        if away.is_set():
            raise SignerUnavailable("away")
        return real(data)

    monkeypatch.setattr(gw.chain.key, "sign", sign)
    all_under_way(gw, made := 12)
    got = await asyncio.gather(*(call(gw, "v-7", "get_session") for _ in range(made)))
    assert {code(a) for a in got} == {"signer_unavailable"}
    assert gw.health()["unsigned"] == made == len(gw.intents.pending())
    # a close would not count them yet
    assert code(await gw.close("v-7", AUTH)) == "signer_unavailable"
    away.clear()
    await gw.ask_signer_again()
    receipts = opened(gw, vault)
    calls = [o.payload for o in receipts if "tool" in o.payload]
    assert len(calls) == made and len({p["receipt_id"] for p in calls}) == made and linked(receipts)
    assert json.loads((await gw.close("v-7", AUTH)).body)["calls"] == made


@run
async def test_a_vault_that_goes_away_again_in_between_signs_the_rest_later(with_vault, vault, monkeypatch):
    gw = with_vault()
    await reset("v-8")
    real, left = gw.chain.key.sign, [0]

    def sign(data):
        if not left[0]:
            raise SignerUnavailable("away")
        left[0] -= 1
        return real(data)

    monkeypatch.setattr(gw.chain.key, "sign", sign)
    all_under_way(gw, waiting := 6)
    await asyncio.gather(*(call(gw, "v-8", "get_session") for _ in range(waiting)))
    assert gw.health()["unsigned"] == waiting
    left[0] = 1
    await gw.ask_signer_again()
    assert gw.health()["unsigned"] == waiting - 1 and gw.health()["status"] == "no_signer"
    left[0] = 100
    await gw.ask_signer_again()
    assert gw.health()["status"] == "ok" and gw.chain.seq == waiting
    assert linked(opened(gw, vault)) and not gw.intents.pending()


@run
async def test_a_refund_is_paid_once_although_the_vault_went_away(with_vault, vault):
    gw = with_vault()
    await start(gw, "v-9")
    vault.fail = [503] * 3
    a = await call(gw, "v-9", "execute_refund", refund())
    assert a.status == 503 and "same idempotency key" in a.body.decode()
    await gw.ask_signer_again()
    again = await call(gw, "v-9", "execute_refund", refund())  # as the answer says
    assert again.status == 200 and json.loads(again.body)["duplicate"] is True
    assert await refunded("v-9") == 1000.0


@run
async def test_a_session_is_not_closed_before_its_late_call_is_signed(with_vault, vault):
    """The vault is back already, and the gateway has not asked it again yet."""
    gw = with_vault()
    await reset("v-11")
    vault.fail = [503] * 3
    assert (await call(gw, "v-11", "get_session")).status == 503
    assert not vault.fail and code(await gw.close("v-11", AUTH)) == "signer_unavailable"
    await gw.ask_signer_again()
    assert json.loads((await gw.close("v-11", AUTH)).body)["calls"] == 1


@run
async def test_a_call_that_is_about_to_go_out_when_the_vault_goes_away_does_not(
    with_vault, vault, monkeypatch
):
    gw = with_vault()
    await reset("v-12")
    real = gw.intents.open

    def meanwhile(*args):
        real(*args)
        gw.no_signer = "away"

    monkeypatch.setattr(gw.intents, "open", meanwhile)
    a = await call(gw, "v-12", "get_session")
    assert code(a) == "signer_unavailable" and "was sent" not in a.body.decode()
    assert not gw.upstream_transport.requests and not gw.intents.pending()


@run
async def test_a_refused_call_is_not_said_to_have_been_sent(with_vault, vault):
    gw = with_vault()
    await reset("v-10")
    vault.fail = [503] * 3
    a = await call(gw, "v-10", "execute_refund", refund())
    assert code(a) == "signer_unavailable" and "was sent" not in a.body.decode()
    await gw.ask_signer_again()
    assert opened(gw, vault)[0].payload["decision"] == "BLOCK"


@run
async def test_a_vault_known_to_be_away_costs_no_call(with_vault, vault):
    gw = with_vault()
    await reset("v-5")
    vault.fail = [503] * 3
    await gw.checkpoint()
    assert gw.health()["status"] == "no_signer"
    a = await call(gw, "v-5", "get_session")
    assert a.status == 503 and json.loads(a.body)["error"]["code"] == "signer_unavailable"
    await gw.ask_signer_again()
    assert gw.health()["status"] == "ok" and (await call(gw, "v-5", "get_session")).status == 200


def test_a_gateway_trusts_the_ca_its_configuration_names(env, monkeypatch, tmp_path):  # noqa: F811
    ca, server = own_ca(tmp_path)
    fake = FakeVault(tls=server)
    monkeypatch.setenv("VAULT_TOKEN", fake.token)
    monkeypatch.setenv("CS_USER_KEY", "a-key-for-end-users")
    at = {"url": fake.url, "key": "gw", "token": "env:VAULT_TOKEN"}
    try:
        for named in ({"ca_file": str(ca)}, {}):
            signing = {"key_id": "cs-gateway/1", "vault": {**at, **named}}
            if named:
                assert make(env, signing=signing, user_key="env:CS_USER_KEY")[0].health()["status"] == "ok"
            else:
                with pytest.raises(SignerUnavailable, match="not trusted"):
                    make(env, signing=signing, user_key="env:CS_USER_KEY")
    finally:
        fake.stop()


def test_what_the_configuration_asks_for(env, with_vault, vault):  # noqa: F811
    with pytest.raises(ConfigError, match="give `user_key`"):
        with_vault(user_key=None)
    with pytest.raises(ConfigError, match="key_file or vault"):
        make(env, signing={"key_id": "a"})
    with pytest.raises(ConfigError, match="token or token_file"):
        with_vault(signing={"key_id": "a", "vault": {"url": vault.url, "key": "gw"}})
    vault.meta = {"exportable": True}
    with pytest.raises(ConfigError, match="can give this key out"):
        with_vault()
    vault.meta, vault.fail = {}, [503] * 3
    with pytest.raises(SignerUnavailable):
        with_vault()


def test_pubkey_prints_the_key_to_register(env, vault, monkeypatch, capsys):  # noqa: F811
    monkeypatch.setenv("VAULT_TOKEN", vault.token)
    raw = yaml.safe_load(CONFIG.read_text())
    raw |= {"policy": str(CONFIG.parent / raw["policy"]), "user_key": "env:CS_USER_KEY"}
    raw["signing"] = {"key_id": "a", "vault": {"url": vault.url, "key": "gw", "token": "env:VAULT_TOKEN"}}
    raw.pop("tool_definitions")
    (env["dir"] / "g.yaml").write_text(yaml.safe_dump(raw))
    assert cli.main(["pubkey", "--config", str(env["dir"] / "g.yaml")]) == 0
    assert capsys.readouterr().out.strip() == rc.public_key_b64(vault.keys[1])
    vault.token = "s.other"
    assert cli.main(["pubkey", "--config", str(env["dir"] / "g.yaml")]) == 2
