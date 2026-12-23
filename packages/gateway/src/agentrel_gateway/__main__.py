"""agentrel-gateway serve --config gateway.yaml [--host 0.0.0.0 --port 8300]
                        [--key-file F] [--spool-dir D] [--upstream NAME=URL] [--platform URL]
                        [--mcp-server NAME=URL] [--mcp-issuer NAME=URL] [--subject-jwks URL]
agentrel-gateway keygen --out gateway.key     (prints the public key to register)
agentrel-gateway pubkey --key-file gateway.key

The flags override the file for one deployment (a container's paths, its upstream hosts);
`--platform URL` sends receipts there with the key in AGENTREL_GATEWAY_KEY."""

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

import yaml
from agentrel_guardrails.receipts import public_key_b64

from agentrel_gateway.config import ConfigError, load_config
from agentrel_gateway.service import KeyFileError, load_signing_key, write_signing_key


def _overrides(args: argparse.Namespace) -> dict[str, Any]:
    raw = yaml.safe_load(open(args.config).read()) or {}  # noqa: SIM115, PTH123
    out: dict[str, Any] = {}
    if args.key_file:
        out["signing"] = {**raw.get("signing", {}), "key_file": str(Path(args.key_file).resolve())}
    if args.spool_dir:
        out["spool_dir"] = str(Path(args.spool_dir).resolve())
    if args.upstream:
        ups = {k: dict(v) for k, v in (raw.get("upstreams") or {}).items()}
        for item in args.upstream:
            name, _, url = item.partition("=")
            if name not in ups or not url:
                raise ConfigError(f"--upstream {item!r}: give NAME=URL for an upstream in the config")
            ups[name]["url"] = url
        out["upstreams"] = ups
    mcp_server, mcp_issuer = getattr(args, "mcp_server", []), getattr(args, "mcp_issuer", [])
    if mcp_server or mcp_issuer:
        servers = {k: dict(v) for k, v in (raw.get("mcp_servers") or {}).items()}
        for flag, items in (("--mcp-server", mcp_server), ("--mcp-issuer", mcp_issuer)):
            for item in items:
                name, _, url = item.partition("=")
                if name not in servers or not url:
                    raise ConfigError(f"{flag} {item!r}: give NAME=URL for an MCP server in the config")
                if flag == "--mcp-server":
                    servers[name]["url"] = url
                elif not servers[name].get("auth"):
                    raise ConfigError(f"{flag} {item!r}: MCP server {name!r} has no auth")
                else:
                    servers[name]["auth"] = {**servers[name]["auth"], "issuer": url}
        out["mcp_servers"] = servers
    if jwks := getattr(args, "subject_jwks", None):
        if not raw.get("subject"):
            raise ConfigError("--subject-jwks: the config has no `subject`")
        out["subject"] = {**raw["subject"], "jwks_url": jwks, "jwks_file": None}
    if args.platform:
        platform = raw.get("platform") or {}
        out["platform"] = {**platform, "url": args.platform, "api_key": "env:AGENTREL_GATEWAY_KEY"}
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentrel-gateway")
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run the gateway")
    serve.add_argument("--config", required=True)
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8300)
    serve.add_argument("--key-file")
    serve.add_argument("--spool-dir")
    serve.add_argument("--upstream", action="append", default=[], metavar="NAME=URL")
    serve.add_argument("--platform", metavar="URL")
    serve.add_argument("--mcp-server", action="append", default=[], metavar="NAME=URL")
    serve.add_argument("--mcp-issuer", action="append", default=[], metavar="NAME=URL")
    serve.add_argument("--subject-jwks", metavar="URL", help="where the keys of `subject` are read")
    keygen = sub.add_parser("keygen", help="create a signing key file")
    keygen.add_argument("--out", required=True)
    pubkey = sub.add_parser("pubkey", help="print the public key of a signing key file")
    pubkey.add_argument("--key-file", required=True)
    args = parser.parse_args(argv)

    if args.cmd == "keygen":
        try:
            public = write_signing_key(args.out)
        except FileExistsError:
            print(f"{args.out} exists; not overwriting a signing key", file=sys.stderr)
            return 2
        print(public)
        return 0
    if args.cmd == "pubkey":
        try:
            print(public_key_b64(load_signing_key(args.key_file)))
        except (KeyFileError, OSError) as exc:
            print(f"cannot read the key: {exc}", file=sys.stderr)
            return 2
        return 0

    import uvicorn

    from agentrel_gateway.app import create_app
    from agentrel_gateway.service import ToolGateway

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        gw = ToolGateway(load_config(args.config, _overrides(args)))
    except (ConfigError, KeyFileError, OSError, yaml.YAMLError) as exc:
        print(f"cannot start: {exc}", file=sys.stderr)
        return 2
    uvicorn.run(create_app(gw), host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    sys.exit(main())
