"""What the tool gateway's receipts cost: signing, the intent journal and fsync, per call.

    uv run python scripts/perf/gateway.py                      # in a temp directory
    uv run python scripts/perf/gateway.py --dir /data/spool    # on the disk the spool will use
    uv run python scripts/perf/gateway.py --json gateway-report.json

Two parts, both in process, with no network and no platform:

1. The steps alone, one at a time on one thread: signing a receipt (validate, canonical JSON,
   Ed25519), appending it to the spool (write + fsync), opening an intent (write + fsync +
   rename + directory fsync) and closing it (unlink). On macOS `os.fsync`
   does not flush the drive's cache; the `F_FULLFSYNC` rows show what a flush that survives
   power loss costs there.
2. Whole calls through `ToolGateway.call`, as the agent's HTTP handler makes them, against an
   upstream that answers at once (or after `--upstream-ms`), at several concurrency levels:
   an allowed call (intent, upstream, receipt), a refused one (receipt only), and the allowed
   call again with fsync turned off, so the difference is what durability costs. Each call's
   time is split into its steps, and time waiting for the chain's lock is shown apart.

The demo gateway's configuration and policy are used, with the observer and the MCP servers
left out. The upstream is a stub, so the numbers are the gateway's own cost.
"""

import argparse
import asyncio
import base64
import fcntl
import json
import os
import platform
import statistics
import sys
import tempfile
import time
from collections import defaultdict
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import jwt
from agentrel_gateway import ToolGateway, load_config
from agentrel_gateway.config import SubjectTokens
from agentrel_gateway.intents import Intents
from agentrel_gateway.service import load_signing_key, write_signing_key
from agentrel_gateway.spool import Record, Spool
from agentrel_gateway.subject import Verifier
from agentrel_guardrails import receipts as rc
from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

CONFIG = Path(__file__).parents[2] / "examples/customer-service/gateway/gateway.yaml"
AGENT_KEY = "perf-agent-credential-0123456789"
TOKEN_KEY = "perf-gateway-token-key-0123456789"
AUTH = {"Authorization": f"Bearer {AGENT_KEY}"}
ALLOWED = "get_session"  # no authentication in the demo policy: allowed, goes upstream
REFUSED = "no_such_tool"  # not in the policy's allowlist: refused, signed, never sent

# ------------------------------------------------------------------ statistics


def pct(values: list[float], q: float) -> float:
    s = sorted(values)
    return s[min(len(s) - 1, int(len(s) * q))] if s else 0.0


def dist(ms: list[float]) -> dict[str, float]:
    return {
        "n": len(ms),
        "p50": round(pct(ms, 0.50), 3),
        "p95": round(pct(ms, 0.95), 3),
        "p99": round(pct(ms, 0.99), 3),
        "max": round(max(ms), 3) if ms else 0.0,
        "mean": round(statistics.fmean(ms), 3) if ms else 0.0,
    }


def row(name: str, d: dict[str, float], extra: str = "") -> str:
    cols = "  ".join(f"{q} {d[q]:>8.3f}" for q in ("p50", "p95", "p99", "max"))
    return f"  {name:<34} {cols}  {extra}"


def timed(fn: Callable[[], Any], n: int) -> list[float]:
    out = []
    for _ in range(n):
        t = time.perf_counter()
        fn()
        out.append((time.perf_counter() - t) * 1000)
    return out


@contextmanager
def full_fsync():
    """macOS: make os.fsync flush the drive's cache too (F_FULLFSYNC), as durable writes need."""
    real = os.fsync

    def fsync(fd: Any) -> None:
        fcntl.fcntl(fd, fcntl.F_FULLFSYNC)

    os.fsync = fsync
    try:
        yield
    finally:
        os.fsync = real


@contextmanager
def _nothing():
    yield


@contextmanager
def no_fsync():
    real = os.fsync
    os.fsync = lambda fd: None
    try:
        yield
    finally:
        os.fsync = real


# ------------------------------------------------------------------ 1. the steps alone


def sample_receipt(base: Path) -> dict[str, Any]:
    """A receipt body as the gateway builds it for an allowed call, before signing: taken from
    one real call, so it stays valid as the receipt's schema changes."""
    gw = make_gateway(base / "sample", 0)
    asyncio.run(gw.call(ALLOWED, {}, {**AUTH, "X-Session-Id": "perf-sample"}))
    envelope = next(r.envelope for r in gw.spool.pending(10)[0] if r.kind == "receipt")
    payload = json.loads(base64.b64decode(envelope["payload"]))
    chained = {"v", "receipt_id", "gateway_id", "key_id", "seq", "prev", "at", "kind"}
    return {k: v for k, v in payload.items() if k not in chained}


def steps(base: Path, n: int) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    keyfile = base / "steps.key"
    write_signing_key(keyfile)
    chain = rc.ReceiptChain("perf-gw", "perf/1", load_signing_key(keyfile))
    body = sample_receipt(base)
    envelopes = []

    def sign() -> None:
        envelopes.append(chain.call(body))

    out["sign (validate + JSON + Ed25519)"] = dist(timed(sign, n))
    env = envelopes[-1]
    out["  of which Ed25519 alone"] = dist(timed(lambda: chain.key.sign(b"x" * 900), n))
    out.update(subject_steps(n))
    print(f"  envelope size: {len(json.dumps(env))} bytes")

    variants: list[tuple[str, Callable[[], Any]]] = [("", _nothing)]
    if sys.platform == "darwin":
        variants.append((" [F_FULLFSYNC]", full_fsync))
    for label, ctx in variants:
        with ctx():
            out.update(disk_steps(base / f"steps{label.strip(' []').lower()}", label, env, body, n))
    return out


def subject_steps(n: int) -> dict[str, dict[str, float]]:
    """What a token that names the user costs (ADR-0034), with its keys already read."""
    now = int(time.time())
    claims = {
        "iss": "https://login.perf.example",
        "aud": "perf-gw",
        "sub": "C-1001",
        "act": {"sub": "agent://perf"},
        "scope": "orders:read refunds:write",
        "iat": now,
        "exp": now + 3600,
    }
    keys: dict[str, tuple[Any, Any]] = {
        "ES256": (ec.generate_private_key(ec.SECP256R1()), jwt.algorithms.ECAlgorithm),
        "RS256": (rsa.generate_private_key(65537, 2048), jwt.algorithms.RSAAlgorithm),
        "EdDSA": (ed25519.Ed25519PrivateKey.generate(), jwt.algorithms.OKPAlgorithm),
    }
    out = {}
    for alg, (key, kind) in keys.items():
        with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
            f.write(json.dumps({"keys": [{**json.loads(kind.to_jwk(key.public_key())), "kid": alg}]}))
            f.flush()
            conf = SubjectTokens(issuer=claims["iss"], audience="perf-gw", jwks_file=f.name)
            verifier = Verifier(conf, Path)
        token = jwt.encode(claims, key, algorithm=alg, headers={"kid": alg})

        async def many(v: Verifier = verifier, t: str = token) -> list[float]:
            ms = []
            for _ in range(n):
                began = time.perf_counter()
                await v.verify(t, "agent://perf")
                ms.append((time.perf_counter() - began) * 1000)
            return ms

        out[f"verify the user's token ({alg})"] = dist(asyncio.run(many()))
    return out


def disk_steps(d: Path, label: str, env: dict[str, Any], body: dict[str, Any], n: int) -> dict[str, Any]:
    spool, intents = Spool(d), Intents(d)
    rec = Record("receipt", 1, "sha256:x", env)
    rids = [uuid4() for _ in range(n)]
    out = {f"spool append (write+fsync){label}": dist(timed(lambda: spool.append(rec), n))}
    it = iter(rids)
    out[f"intent open (+rename+dir fsync){label}"] = dist(timed(lambda: intents.open(next(it), body), n))
    it = iter(rids)
    out[f"intent done (unlink){label}"] = dist(timed(lambda: intents.done(next(it)), n))
    return out


# ------------------------------------------------------------------ 2. whole calls


class Upstream(httpx.AsyncBaseTransport):
    def __init__(self, delay_ms: float):
        self.delay = delay_ms / 1000

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.delay:
            await asyncio.sleep(self.delay)
        return httpx.Response(200, json={"session": "perf", "ok": True})


def make_gateway(d: Path, delay_ms: float) -> ToolGateway:
    os.environ["CS_GATEWAY_AGENT_KEY"] = AGENT_KEY
    os.environ["CS_GATEWAY_TOKEN_KEY"] = TOKEN_KEY
    d.mkdir(parents=True)
    write_signing_key(d / "gateway.key")
    cfg = load_config(
        CONFIG,
        {
            "signing": {"key_id": "cs-gateway/1", "key_file": str(d / "gateway.key")},
            "spool_dir": str(d / "spool"),
            "observer": None,
            "mcp_servers": {},
            "tool_definitions": None,
            "facts": {},
        },
    )
    return ToolGateway(cfg, upstream_transport=Upstream(delay_ms))


class Split:
    """Times the steps of each call by wrapping the gateway's own methods."""

    def __init__(self, gw: ToolGateway):
        self.t: dict[str, list[float]] = defaultdict(list)
        self.gw = gw
        self._wrap(gw.intents, "open", "intent open")
        self._wrap(gw.intents, "done", "intent done")
        self._wrap(gw.chain, "call", "sign")
        self._wrap(gw.spool, "write", "spool write")
        flushed = gw.spool.flushed

        async def timed_flushed(offset: int) -> None:
            t = time.perf_counter()
            try:
                await flushed(offset)
            finally:
                self.t["spool flush (shared)"].append((time.perf_counter() - t) * 1000)

        gw.spool.flushed = timed_flushed  # type: ignore[method-assign]
        self.flushes = 0
        fsync = gw.spool._fsync

        def counted() -> None:
            self.flushes += 1
            fsync()

        gw.spool._fsync = counted  # type: ignore[method-assign]
        lock = gw.lock
        split = self

        class TimedLock:
            async def __aenter__(self) -> None:
                t = time.perf_counter()
                await lock.acquire()
                split.t["wait for chain lock"].append((time.perf_counter() - t) * 1000)

            async def __aexit__(self, *exc: object) -> None:
                lock.release()

        gw.lock = TimedLock()  # type: ignore[assignment]

    def _wrap(self, obj: Any, name: str, label: str) -> None:
        fn = getattr(obj, name)

        def wrapped(*a: Any, **kw: Any) -> Any:
            t = time.perf_counter()
            try:
                return fn(*a, **kw)
            finally:
                self.t[label].append((time.perf_counter() - t) * 1000)

        setattr(obj, name, wrapped)


async def drive(gw: ToolGateway, tool: str, concurrency: int, total: int) -> tuple[list[float], float, int]:
    lat: list[float] = []
    errors = 0
    left = total

    async def user(i: int) -> None:
        nonlocal left, errors
        h = {**AUTH, "X-Session-Id": f"perf-{i}"}
        while left > 0:
            left -= 1
            t = time.perf_counter()
            a = await gw.call(tool, {}, h)
            lat.append((time.perf_counter() - t) * 1000)
            if a.status >= 500:
                errors += 1

    t0 = time.perf_counter()
    await asyncio.gather(*(user(i) for i in range(concurrency)))
    return lat, time.perf_counter() - t0, errors


def calls(base: Path, levels: list[int], total: int, delay_ms: float) -> list[dict[str, Any]]:
    out = []
    cases: list[tuple[str, str, Callable[[], Any]]] = [
        ("allowed", ALLOWED, _nothing),
        ("refused", REFUSED, _nothing),
        ("allowed, no fsync", ALLOWED, no_fsync),
    ]
    if sys.platform == "darwin":
        cases.append(("allowed, F_FULLFSYNC", ALLOWED, full_fsync))
    for c in levels:
        for name, tool, ctx in cases:
            gw = make_gateway(base / f"gw-{name.replace(' ', '').replace(',', '-')}-{c}", delay_ms)
            with ctx():
                asyncio.run(drive(gw, tool, c, min(200, total)))  # warm up, then measure afresh
                split = Split(gw)
                lat, secs, errors = asyncio.run(drive(gw, tool, c, total))
            steps_ms = {k: dist(v) for k, v in split.t.items()}
            res: dict[str, Any] = {
                "case": name,
                "concurrency": c,
                "calls_per_s": round(len(lat) / secs),
                "errors": errors,
                "spool_flushes_per_call": round(split.flushes / len(lat), 3),
                "call": dist(lat),
                "steps": steps_ms,
            }
            out.append(res)
            print(
                row(
                    f"c={c:<3} {name}",
                    res["call"],
                    f"{res['calls_per_s']:>6}/s  err {errors}  flush/call {res['spool_flushes_per_call']}",
                )
            )
            for k in (
                "sign",
                "spool write",
                "spool flush (shared)",
                "intent open",
                "intent done",
                "wait for chain lock",
            ):
                if k in steps_ms:
                    print(row(f"        {k}", steps_ms[k]))
    return out


# ------------------------------------------------------------------ main


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dir", help="where the spool goes (default: a temp directory); its disk is measured")
    ap.add_argument("--n", type=int, default=2000, help="repetitions per step")
    ap.add_argument("--calls", type=int, default=3000, help="calls per case and concurrency level")
    ap.add_argument("--concurrency", default="1,16,64")
    ap.add_argument("--upstream-ms", type=float, default=0, help="the stub upstream's answer time")
    ap.add_argument("--json", help="write the results here")
    args = ap.parse_args()

    with tempfile.TemporaryDirectory(prefix="gw-perf-", dir=args.dir) as tmp:
        base = Path(tmp)
        print(f"{platform.platform()}, Python {platform.python_version()}, spool in {base}")
        print(f"\n1. The steps alone ({args.n} each, ms)")
        s = steps(base, args.n)
        for k, d in s.items():
            print(row(k, d))
        levels = [int(x) for x in args.concurrency.split(",")]
        print(f"\n2. Whole calls ({args.calls} per case, upstream {args.upstream_ms:g} ms, ms)")
        c = calls(base, levels, args.calls, args.upstream_ms)
    if args.json:
        Path(args.json).write_text(
            json.dumps(
                {
                    "platform": platform.platform(),
                    "python": platform.python_version(),
                    "upstream_ms": args.upstream_ms,
                    "steps": s,
                    "calls": c,
                },
                indent=2,
            )
        )
        print(f"\nwritten to {args.json}")


if __name__ == "__main__":
    main()
