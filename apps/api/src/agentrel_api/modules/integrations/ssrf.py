"""Outbound URL guard for user-configured agent endpoints (threat T1)."""

import ipaddress
import socket
from urllib.parse import urlsplit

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
