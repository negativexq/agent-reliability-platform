"""agentrel-gateway serve --config gateway.yaml [--host 0.0.0.0 --port 8300]
                        [--key-file F] [--spool-dir D] [--upstream NAME=URL] [--platform URL]
                        [--mcp-server NAME=URL] [--mcp-issuer NAME=URL] [--subject-jwks URL]
agentrel-gateway pin --config gateway.yaml [--check]   (writes what the MCP servers say about their
                        tools now, for a person to read; --check only compares)
agentrel-gateway probe --gateway URL   (from the agent's network, with AGENTREL_PROBE_TOKEN: can the agent
                        go around the gateway? exit code 0: no, 1: yes or not known, 2: not checked)
agentrel-gateway forward --port P --to HOST:PORT   (the published port of an agent on an internal network)
agentrel-gateway keygen --out gateway.key     (prints the public key to register)
agentrel-gateway pubkey --key-file gateway.key

The flags override the file for one deployment (a container's paths, its upstream hosts);
`--platform URL` sends receipts there with the key in AGENTREL_GATEWAY_KEY."""

import argparse
import asyncio
import contextlib
import json
import sys
from pathlib import Path
from typing import Any

import yaml
from agentrel_guardrails.receipts import public_key_b64

from agentrel_gateway import boundary
from agentrel_gateway.config import ConfigError, GatewayConfig, load_config
from agentrel_gateway.mcp_client import McpUpstream, UpstreamError
from agentrel_gateway.pins import GONE, Pins, definition, differs, dump, hidden, load
from agentrel_gateway.service import KeyFileError, load_signing_key, signing_key, write_signing_key


def _overrides(args: argparse.Namespace) -> dict[str, Any]:
    raw = yaml.safe_load(open(args.config).read()) or {}  # noqa: SIM115, PTH123
    out: dict[str, Any] = {}
    if getattr(args, "key_file", None):
        out["signing"] = {**raw.get("signing", {}), "key_file": str(Path(args.key_file).resolve())}
    if getattr(args, "spool_dir", None):
        out["spool_dir"] = str(Path(args.spool_dir).resolve())
    if getattr(args, "upstream", None):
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
    if getattr(args, "platform", None):
        platform = raw.get("platform") or {}
        out["platform"] = {**platform, "url": args.platform, "api_key": "env:AGENTREL_GATEWAY_KEY"}
    return out


async def _ask(config: GatewayConfig) -> Pins:
    """What each MCP server says now about the tools the config lists."""
    out: Pins = {}
    for name, server in config.mcp_servers.items():
        out[name] = {}
        for t in await McpUpstream(name, server, config.path).tools({}):
            said = definition(t) | {"name": server.upstream_name(t.name)}
            if differs(out[name].setdefault(t.name, said), said):
                raise ConfigError(f"MCP server {name!r} lists {t.name!r} twice, with two definitions")
        if lacking := sorted(set(server.tools) - set(out[name])):
            raise ConfigError(f"MCP server {name!r} does not have {', '.join(lacking)}")
    return out


def pin(config: GatewayConfig, check: bool) -> int:
    """Prints every difference between the file and the servers; without `check`, writes the file."""
    path = config.path(config.tool_definitions or "tools.lock.json")
    old: Pins = load(path) if path.exists() else {}
    new = asyncio.run(_ask(config))
    changed = 0
    for server in sorted({*old, *new}):
        for tool in sorted({*old.get(server, {}), *new.get(server, {})}):
            was, now = old.get(server, {}).get(tool), new.get(server, {}).get(tool)
            if hidden(now):
                print(f"! {tool}: has characters that do not show; they are written as \\u... in the file")
            parts = differs(was, now) if was and now else [GONE if was else "new"]
            changed += bool(parts)
            for part in parts:
                print(f"{'-' if part == GONE else '+' if part == 'new' else '~'} {tool}: {part}")
                if was and now:
                    for sign, d in (("-", was), ("+", now)):
                        print(f"    {sign} {json.dumps(d.get(part), ensure_ascii=hidden(d.get(part)))}")
                elif now:
                    text = now.get("description")
                    print(f"    + {json.dumps(text, ensure_ascii=hidden(text))}")
    if check:
        print(f"{changed} tool(s) not as pinned" if changed else "every tool is as pinned")
        return 1 if changed else 0
    path.write_text(dump(new), encoding="utf-8")
    print(f"wrote {path}: read it before you use it" if changed else f"{path} is up to date")
    if config.tool_definitions is None:
        print(f"add to the config: tool_definitions: {path.name}")
    return 0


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
    pins = sub.add_parser("pin", help="write down what the MCP servers say about their tools")
    pins.add_argument("--config", required=True)
    pins.add_argument("--check", action="store_true", help="only compare; exit code 1 if one differs")
    pins.add_argument("--mcp-server", action="append", default=[], metavar="NAME=URL")
    pins.add_argument("--mcp-issuer", action="append", default=[], metavar="NAME=URL")
    around = sub.add_parser("probe", help="try to go around the gateway, from the agent's network")
    around.add_argument("--gateway", required=True, metavar="URL", help="as the agent calls it")
    fwd = sub.add_parser("forward", help="pass connections on to one address")
    fwd.add_argument("--host", default="0.0.0.0")  # noqa: S104 - a container's own; publish it on 127.0.0.1
    fwd.add_argument("--port", type=int, required=True)
    fwd.add_argument("--to", required=True, metavar="HOST:PORT")
    keygen = sub.add_parser("keygen", help="create a signing key file")
    keygen.add_argument("--out", required=True)
    pubkey = sub.add_parser("pubkey", help="print the public key of a signing key")
    which = pubkey.add_mutually_exclusive_group(required=True)
    which.add_argument("--key-file")
    which.add_argument("--config", help="the key this configuration signs with, also one in a vault")
    args = parser.parse_args(argv)

    if args.cmd == "probe":
        return boundary.probe(args.gateway)
    if args.cmd == "forward":
        host, _, port = args.to.rpartition(":")
        if not host or not port.isdigit():
            print("--to: give HOST:PORT", file=sys.stderr)
            return 2

        async def forever() -> None:
            async with await boundary.forward(args.host, args.port, (host, int(port))) as server:
                await server.serve_forever()

        with contextlib.suppress(KeyboardInterrupt):
            asyncio.run(forever())
        return 0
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
            key = signing_key(load_config(args.config)) if args.config else load_signing_key(args.key_file)
            print(public_key_b64(key))
        except (ConfigError, KeyFileError, OSError, yaml.YAMLError) as exc:
            print(f"cannot read the key: {exc}", file=sys.stderr)
            return 2
        return 0

    if args.cmd == "pin":
        try:
            config = load_config(args.config, _overrides(args))
            if not config.mcp_servers:
                raise ConfigError("the config has no mcp_servers")
            return pin(config, args.check)
        except (ConfigError, OSError, yaml.YAMLError) as exc:
            print(f"cannot pin: {exc}", file=sys.stderr)
        except UpstreamError as exc:
            print(f"cannot pin: {exc.message}", file=sys.stderr)
        return 2

    import uvicorn

    from agentrel_gateway import logs, room
    from agentrel_gateway.app import create_app
    from agentrel_gateway.remembered import StateUnavailable
    from agentrel_gateway.service import ToolGateway

    try:
        config = load_config(args.config, _overrides(args))
        logs.configure(config.logs, config.gateway_id)
        room.allow_files(config.max_calls)
        gw = ToolGateway(config)
    except (ConfigError, KeyFileError, StateUnavailable, OSError, yaml.YAMLError) as exc:
        print(f"cannot start: {exc}", file=sys.stderr)
        return 2
    # uvicorn's own lines go the same way, or a collector would find two kinds of them
    uvicorn.run(create_app(gw), host=args.host, port=args.port, log_config=None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
