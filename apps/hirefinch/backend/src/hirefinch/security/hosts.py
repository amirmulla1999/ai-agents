"""Checks for hosts users type in (SMTP servers, LLM endpoints): the server must never be steered
at private networks, cloud metadata addresses or odd ports (SSRF)."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

SMTP_PORTS = frozenset({25, 465, 587, 2525})


class UnsafeHost(ValueError):
    pass


def _public(address: str) -> bool:
    """Globally routable only: also refuses shared space such as 100.64.0.0/10 (carrier NAT, Tailscale)."""
    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not (ip.is_multicast or ip.is_reserved)


def ensure_public_host(host: str, *, allow_private: bool = False) -> None:
    host = host.strip().lower()
    if not host or len(host) > 253 or any(c in host for c in "/@ \\"):
        raise UnsafeHost("enter a host name such as smtp.gmail.com")
    if allow_private:
        return
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise UnsafeHost(f"cannot resolve {host}") from exc
    if not addresses or not all(_public(a) for a in addresses):
        raise UnsafeHost(f"{host} points to a private or reserved address, which is not allowed")


def connect_public(host: str, port: int, timeout: float | None, *, allow_private: bool = False) -> socket.socket:
    """Resolve once, refuse private or reserved answers, and connect to the address that was checked, so a DNS
    answer that changes after ``ensure_public_host`` (DNS rebinding) cannot reach an internal service. For mail
    clients (smtplib, imaplib); TLS is then wrapped with the host name, so certificates are still checked."""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeHost(f"cannot resolve {host}") from exc
    if not infos:
        raise UnsafeHost(f"cannot resolve {host}")
    if not allow_private and not all(_public(info[4][0]) for info in infos):
        raise UnsafeHost(f"{host} points to a private or reserved address, which is not allowed")
    error: OSError | None = None
    for family, kind, proto, _, address in infos:
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(timeout)
            sock.connect(address)
            return sock
        except OSError as exc:
            sock.close()
            error = exc
    assert error is not None
    raise error


def ensure_smtp_target(host: str, port: int, *, allow_private: bool = False) -> None:
    if port not in SMTP_PORTS:
        raise UnsafeHost(f"SMTP port must be one of {sorted(SMTP_PORTS)}")
    ensure_public_host(host, allow_private=allow_private)


def ensure_https_endpoint(url: str, *, allow_private: bool = False) -> str:
    parts = urlsplit(url.strip())
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise UnsafeHost("the endpoint must be an https:// URL without credentials")
    ensure_public_host(parts.hostname, allow_private=allow_private)
    return url.strip().rstrip("/")
