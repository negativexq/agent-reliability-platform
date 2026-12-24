"""A stand-in for the transit engine of Vault and OpenBao, over a real socket: the two calls the signer
makes, with the answers OpenBao 2.7.4 gave (tests/integration/test_real_vault.py asks a real one)."""

import base64
import json
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


class FakeVault:
    def __init__(self, tls: ssl.SSLContext | None = None) -> None:
        self.token = "s.vault-token"
        self.keys = {1: Ed25519PrivateKey.generate()}
        self.meta: dict = {}
        self.fail: list = []  # what the next answers are instead: a status, a body, or "hang up"
        self.seen: list[tuple[str, str, dict]] = []
        self.lock = threading.Lock()
        vault = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_) -> None: ...

            def _say(self, status: int, body: dict, headers: dict | None = None) -> None:
                raw = json.dumps(body).encode()
                self.send_response(status)
                for k, v in {"Content-Length": str(len(raw)), **(headers or {})}.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(raw)

            def _do(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                with vault.lock:
                    vault.seen.append((self.command, self.path, dict(self.headers)))
                    instead = vault.fail.pop(0) if vault.fail else None
                if instead == "hang up":
                    self.connection.close()
                elif isinstance(instead, dict):
                    self._say(200, instead)
                elif isinstance(instead, tuple):
                    self._say(instead[0], {"errors": ["1 error: policy secret-name"]}, instead[1])
                elif isinstance(instead, int):
                    self._say(instead, {"errors": ["1 error: policy secret-name"]})
                elif self.headers.get("X-Vault-Token") != vault.token:
                    self._say(403, {"errors": ["permission denied"]})
                elif self.command == "GET" and self.path == "/v1/transit/keys/gw":
                    self._say(200, {"data": vault.key_info()})
                elif self.command == "POST" and self.path == "/v1/transit/sign/gw":
                    body = json.loads(raw)
                    v = body["key_version"]
                    if v < vault.meta.get("min_encryption_version", 0):
                        return self._say(500, {"errors": ["1 error occurred: cannot sign with this version"]})
                    sig = vault.keys[v].sign(base64.b64decode(body["input"]))
                    self._say(200, {"data": {"signature": f"vault:v{v}:{base64.b64encode(sig).decode()}"}})
                else:
                    self._say(404, {"errors": []})

            do_GET = do_POST = _do

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        if tls:
            self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.url = f"{'https' if tls else 'http'}://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()

    def key_info(self) -> dict:
        public = {
            str(v): {"public_key": base64.b64encode(k.public_key().public_bytes_raw()).decode()}
            for v, k in self.keys.items()
        }
        flags = {"exportable": False, "allow_plaintext_backup": False, "derived": False}
        flags |= {"min_encryption_version": 0, "min_decryption_version": 1}
        return {"type": "ed25519", "keys": public, **flags, **self.meta}

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()
