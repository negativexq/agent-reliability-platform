"""Outbound URL guard for user-configured endpoints: agents, model providers, alert receivers
(threat T1).

`check_url` validates a URL when it is saved and before a request. The guarded transports hold
the same rule at connect time: they resolve the host, refuse it if any address is forbidden,
and connect to the address they checked. A DNS answer that changes between the check and the
connection (DNS rebinding) cannot reach a forbidden address. TLS still uses the host name for
SNI and certificate checks.
"""

import ipaddress
import socket
from collections.abc import Iterable
from typing import Any
from urllib.parse import urlsplit

import httpcore
import httpx

from agentrel_api.core.config import get_settings

_METADATA_IPS = {
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("fd00:ec2::254"),
    ipaddress.ip_address("100.100.100.200"),  # Alibaba metadata
}


class UnsafeEndpoint(ValueError):
    pass


def _host_allowed(host: str, allowlist: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for entry in allowlist:
        if entry.startswith("*.") and host.endswith(entry[1:]):
            return True
        if host == entry:
            return True
    return False


def _ip_forbidden(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return (
        ip in _METADATA_IPS
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_unspecified
        or (ip.is_reserved and not ip.is_loopback)
    )


def check_url(url: str, *, resolve: bool = True, allowlist: list[str] | None = None) -> None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise UnsafeEndpoint(f"scheme '{parts.scheme}' not allowed")
    if not parts.hostname:
        raise UnsafeEndpoint("URL has no host")
    if parts.username or parts.password:
        raise UnsafeEndpoint("credentials in URL are not allowed; use secret references")
    allow = allowlist if allowlist is not None else get_settings().allowed_hosts
    if not _host_allowed(parts.hostname, allow):
        where = "AGENTREL_ALLOWED_AGENT_HOSTS allowlist" if allowlist is None else "allowlist"
        raise UnsafeEndpoint(f"host '{parts.hostname}' is not in the {where}")
    try:
        literal = ipaddress.ip_address(parts.hostname)
        if _ip_forbidden(literal):
            raise UnsafeEndpoint(f"address {literal} is forbidden")
        return
    except ValueError:
        pass
    if not resolve:
        return
    try:
        infos = socket.getaddrinfo(parts.hostname, parts.port or 80, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise UnsafeEndpoint(f"cannot resolve host '{parts.hostname}'") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if _ip_forbidden(ip):
            raise UnsafeEndpoint(f"host '{parts.hostname}' resolves to forbidden address {ip}")


def pinned_addresses(host: str, port: int) -> list[str]:
    """The addresses to connect to for `host`, in resolver order: resolved once, and refused
    if any answer is forbidden."""
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if _ip_forbidden(literal):
            raise UnsafeEndpoint(f"address {literal} is forbidden")
        return [host]
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise UnsafeEndpoint(f"cannot resolve host '{host}'") from exc
    if not infos:
        raise UnsafeEndpoint(f"cannot resolve host '{host}'")
    out: list[str] = []
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if _ip_forbidden(ip):
            raise UnsafeEndpoint(f"host '{host}' resolves to forbidden address {ip}")
        if str(ip) not in out:
            out.append(str(ip))
    return out


def _pin(host: str, port: int) -> list[str]:
    try:
        return pinned_addresses(host, port)
    except UnsafeEndpoint as exc:  # surfaces as httpx.ConnectError, which callers handle
        raise httpcore.ConnectError(str(exc)) from exc


# A host often has several addresses (`localhost`: ::1, then 127.0.0.1) and a service may
# listen on only one of them, so each checked address is tried in turn, as a plain connection
# would; the first that accepts is used.


class _GuardedBackend(httpcore.SyncBackend):
    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.NetworkStream:
        addresses = _pin(host, port)
        for i, address in enumerate(addresses):
            try:
                return super().connect_tcp(address, port, timeout, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout):
                if i == len(addresses) - 1:
                    raise
        raise httpcore.ConnectError(f"cannot connect to '{host}'")  # pragma: no cover


class _GuardedAsyncBackend(httpcore.AnyIOBackend):
    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        addresses = _pin(host, port)
        for i, address in enumerate(addresses):
            try:
                return await super().connect_tcp(address, port, timeout, local_address, socket_options)
            except (httpcore.ConnectError, httpcore.ConnectTimeout):
                if i == len(addresses) - 1:
                    raise
        raise httpcore.ConnectError(f"cannot connect to '{host}'")  # pragma: no cover


def guarded_transport(**kw: Any) -> httpx.HTTPTransport:
    """A sync transport that re-checks and pins the address at connect time (no proxy)."""
    t = httpx.HTTPTransport(**kw)
    t._pool._network_backend = _GuardedBackend()  # type: ignore[union-attr]
    return t


def guarded_async_transport(**kw: Any) -> httpx.AsyncHTTPTransport:
    """An async transport that re-checks and pins the address at connect time (no proxy)."""
    t = httpx.AsyncHTTPTransport(**kw)
    t._pool._network_backend = _GuardedAsyncBackend()  # type: ignore[union-attr]
    return t
