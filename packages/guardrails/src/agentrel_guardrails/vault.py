"""A signing key that stays in HashiCorp Vault or OpenBao (ADR-0042). Their transit engine signs; the private
key never comes here. Used like an `Ed25519PrivateKey`: `sign` and `public_key`.

Every signature is checked against the public key before it is used, so an answer that is wrong, or made with
another key, is an error here and not a receipt that fails later at the platform.
"""

import base64
import json
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import quote, urlsplit

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key

TIMEOUT_S = 3.0
TRIES = 3  # an answer that says no is final; one that does not come is asked for again
MAX_ANSWER = 1_000_000


class Signer(Protocol):
    def sign(self, data: bytes, /) -> bytes: ...
    def public_key(self) -> Ed25519PublicKey: ...


class SignerUnavailable(OSError):
    """There is no signature: the service does not answer, refuses, or answers with something else."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_: Any) -> None:  # the token is for this address only
        return None


def _token(token: str | None, token_file: str | Path | None) -> Callable[[], str]:
    if (token is None) == (token_file is None):
        raise ValueError("give a token or a token file, not both")
    if token is not None:
        return lambda: token
    path = Path(str(token_file))
    return lambda: path.read_text(encoding="utf-8").strip()  # read each time: an agent renews it


class VaultSigner:
    def __init__(
        self,
        url: str,
        key: str,
        *,
        key_version: int = 1,
        token: str | None = None,
        token_file: str | Path | None = None,
        mount: str = "transit",
        namespace: str | None = None,
        allow_http: bool = False,
        ca_file: str | Path | None = None,
    ):
        """Reads the public key and has one signature made, so a wrong setup shows at the start. Raises
        SignerUnavailable, and ValueError for what cannot be right."""
        u = urlsplit(url)
        local = u.hostname in ("localhost", "127.0.0.1", "::1")
        if not u.hostname or not (u.scheme == "https" or (u.scheme == "http" and (local or allow_http))):
            raise ValueError("the vault's url must be https (http only on this machine, or with allow_http)")
        self.base = f"{url.rstrip('/')}/v1/{quote(mount.strip('/'))}"
        self.name, self.version, self.namespace = quote(key, safe=""), key_version, namespace
        self.token = _token(token, token_file)
        try:  # a vault inside a company mostly has a certificate of the company's own CA
            trust = ssl.create_default_context(cafile=str(ca_file) if ca_file else None)
        except OSError as exc:
            raise ValueError(f"the CA file {ca_file} cannot be read: {type(exc).__name__}") from exc
        self.http = urllib.request.build_opener(_NoRedirect, urllib.request.HTTPSHandler(context=trust))
        self._public = self._read_public_key()
        self.sign(b"agentrel: is this the key")

    def public_key(self) -> Ed25519PublicKey:
        return self._public

    def sign(self, data: bytes, /) -> bytes:
        body = {"input": base64.b64encode(data).decode(), "key_version": self.version}
        said = self._ask("POST", f"sign/{self.name}", body).get("signature")
        try:
            sig = str(said).split(":")[2]  # vault:v1:<base64>
            signature = base64.b64decode(sig, validate=True)
            self._public.verify(signature, data)
        except (ValueError, IndexError, InvalidSignature) as exc:
            raise SignerUnavailable(
                f"the vault's signature is not one of version {self.version} of the key"
            ) from exc
        return signature

    def _read_public_key(self) -> Ed25519PublicKey:
        d = self._ask("GET", f"keys/{self.name}")
        if d.get("type") != "ed25519":
            raise ValueError(f"the vault's key is of type {d.get('type')!r}, and receipts need ed25519")
        if d.get("exportable") or d.get("allow_plaintext_backup"):
            raise ValueError("the vault can give this key out (exportable, allow_plaintext_backup)")
        if d.get("derived"):
            raise ValueError("the vault's key is derived: it has no single public key to register")
        for limit in ("min_encryption_version", "min_decryption_version"):  # signing with an older one: a 500
            if self.version < (d.get(limit) or 0):
                raise ValueError(f"version {self.version} of the vault's key is retired ({limit} {d[limit]})")
        versions = d.get("keys")
        entry = versions.get(str(self.version)) if isinstance(versions, dict) else None
        if not isinstance(entry, dict) or not isinstance(entry.get("public_key"), str):
            raise ValueError(f"the vault's key has no version {self.version} with a public key")
        text = entry["public_key"]
        try:
            if text.startswith("-----BEGIN"):
                public = load_pem_public_key(text.encode())
                if isinstance(public, Ed25519PublicKey):
                    return public
                raise ValueError("not ed25519")
            return Ed25519PublicKey.from_public_bytes(base64.b64decode(text, validate=True))
        except ValueError as exc:
            raise SignerUnavailable("the vault's public key cannot be read") from exc

    def _ask(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        for n in range(TRIES):
            if n:
                time.sleep(0.2 * n)
            try:
                headers = {"X-Vault-Token": self.token(), "Content-Type": "application/json"}
                if self.namespace:
                    headers["X-Vault-Namespace"] = self.namespace
                req = urllib.request.Request(  # noqa: S310 - http(s) only, checked above
                    f"{self.base}/{path}",
                    data=json.dumps(body).encode() if body is not None else None,
                    headers=headers,
                    method=method,
                )
                with self.http.open(req, timeout=TIMEOUT_S) as r:
                    data = json.loads(r.read(MAX_ANSWER))["data"]
                    if isinstance(data, dict):
                        return data
                raise SignerUnavailable("the vault answered with something else")
            except urllib.error.HTTPError as exc:
                exc.close()
                if (
                    exc.code < 500 and exc.code != 429
                ):  # what it says may name paths and policies: not repeated
                    raise SignerUnavailable(f"the vault refused ({exc.code}) {method} {path}") from None
                why = f"the vault answered {exc.code}"
            except SignerUnavailable:
                raise
            except (KeyError, TypeError, ValueError):
                raise SignerUnavailable("the vault answered with something else") from None
            except OSError as exc:
                bad = getattr(exc, "reason", None)
                if isinstance(bad, ssl.SSLCertVerificationError):  # asking again does not change it
                    said = f"the vault's certificate is not trusted ({bad.verify_message})"
                    raise SignerUnavailable(f"{said}: name its CA (ca_file)") from None
                why = f"the vault cannot be reached: {type(exc).__name__}"
        raise SignerUnavailable(why)
