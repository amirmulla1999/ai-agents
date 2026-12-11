"""Outbound connections go only to the public address that was checked (no DNS rebinding)."""

from __future__ import annotations

import httpcore
import httpx
import pytest

from hirefinch.net import BlockedURL, PublicOnlyBackend, SafeFetcher, public_transport


class Recorder(httpcore.AsyncNetworkBackend):
    def __init__(self) -> None:
        self.connected: list[tuple[str, int]] = []

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):  # noqa: ANN001
        self.connected.append((host, port))
        raise httpcore.ConnectError("test: stop here")

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):  # noqa: ANN001
        raise AssertionError("not used")

    async def sleep(self, seconds: float) -> None:
        return None


def answers(*rounds: list[str]):
    """A resolver whose answer changes on each lookup, like a rebinding attacker's DNS."""
    queue = list(rounds)

    async def resolve(host: str) -> list[str]:
        return queue.pop(0) if len(queue) > 1 else queue[0]
    return resolve


async def test_connects_only_to_the_checked_public_address():
    inner = Recorder()
    backend = PublicOnlyBackend(resolver=answers(["93.184.216.34", "93.184.216.35"]), inner=inner)
    with pytest.raises(httpcore.ConnectError):
        await backend.connect_tcp("example.com", 443)
    assert inner.connected == [("93.184.216.34", 443), ("93.184.216.35", 443)]  # addresses, never the name again


@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.2.3", "169.254.169.254", "::1", "fd00::1", "0.0.0.0", "100.100.5.5", "::ffff:10.0.0.1"])
async def test_private_answers_are_refused_at_connect_time(address):
    inner = Recorder()
    backend = PublicOnlyBackend(resolver=answers([address]), inner=inner)
    with pytest.raises(httpcore.ConnectError, match="private or reserved"):
        await backend.connect_tcp("rebind.example", 443)
    assert inner.connected == []
    # A mix is refused too: one internal answer is enough to say no.
    mixed = PublicOnlyBackend(resolver=answers(["93.184.216.34", address]), inner=inner)
    with pytest.raises(httpcore.ConnectError):
        await mixed.connect_tcp("rebind.example", 443)
    assert inner.connected == []


async def test_dns_rebinding_between_check_and_connect_is_blocked():
    # The URL check sees a public address; by the time the client connects, DNS answers 127.0.0.1.
    resolver = answers(["93.184.216.34"], ["127.0.0.1"])
    client = httpx.AsyncClient(transport=public_transport(resolver=resolver))
    fetcher = SafeFetcher(client, allowed_hosts=frozenset({"rebind.example"}), user_agent="t", min_interval=0,
                          resolver=resolver, max_retries=0)
    with pytest.raises(Exception) as caught:
        await fetcher.get("https://rebind.example/jobs")
    assert "private or reserved" in str(caught.value.__cause__) and not isinstance(caught.value, BlockedURL)
    await client.aclose()


async def test_local_development_may_allow_private_hosts():
    inner = Recorder()
    backend = PublicOnlyBackend(resolver=answers(["127.0.0.1"]), inner=inner, allow_private=True)
    with pytest.raises(httpcore.ConnectError, match="test: stop here"):
        await backend.connect_tcp("localhost", 8000)
    assert inner.connected == [("127.0.0.1", 8000)]


def test_the_app_client_uses_it(settings):
    from hirefinch.runtime import build_runtime

    rt = build_runtime(settings)
    pool = rt.http._transport._pool
    assert isinstance(pool._network_backend, PublicOnlyBackend)


# ---------------------------------------------------------------- mail clients (smtplib, imaplib)


def _greeting_server(line: bytes):
    """A one-shot local TCP server that greets and closes; returns its port."""
    import socket
    import threading

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def serve() -> None:
        conn, _ = server.accept()
        conn.sendall(line)
        conn.close()
        server.close()

    threading.Thread(target=serve, daemon=True).start()
    return server.getsockname()[1]


def test_mail_connections_refuse_private_addresses_at_connect_time(monkeypatch):
    import socket

    from hirefinch.security import hosts

    calls = {"n": 0}
    real = socket.getaddrinfo

    def rebinding(host, port, *args, **kwargs):  # noqa: ANN001, ANN202
        calls["n"] += 1
        return real("127.0.0.1", port, *args, **kwargs)  # whatever was checked earlier, now it is loopback

    monkeypatch.setattr(socket, "getaddrinfo", rebinding)
    with pytest.raises(hosts.UnsafeHost, match="private"):
        hosts.connect_public("smtp.example.com", 587, 5)
    assert calls["n"] == 1

    from hirefinch.notifications.email import _public_smtp

    plain, _ = _public_smtp(False)
    with pytest.raises(OSError, match="private"):
        plain("smtp.example.com", 587, timeout=5)

    from hirefinch.connectors.job_alerts import _PublicIMAP

    with pytest.raises(OSError, match="private"):
        _PublicIMAP("imap.example.com", 993, timeout=5)


def test_mail_connections_work_when_private_hosts_are_allowed():
    from hirefinch.notifications.email import _public_smtp

    port = _greeting_server(b"220 test ESMTP\r\n")
    plain, _ = _public_smtp(True)
    server = plain("127.0.0.1", port, timeout=5)
    assert server.sock is not None
    server.close()


# ---------------------------------------------------------------- the AI provider's own HTTP client


@pytest.mark.parametrize("provider", ["openai_compatible", "azure_openai"])
def test_ai_provider_client_is_pinned_and_follows_no_redirects(provider, monkeypatch):
    import socket

    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))])
    from hirefinch.config import Settings
    from hirefinch.services.integrations import build_llm

    settings = Settings(_env_file=None, environment="test")

    class Row:
        config = ({"provider": provider, "model": "m", "base_url": "https://api.example.com/v1"} if provider == "openai_compatible"
                  else {"provider": provider, "endpoint": "https://x.openai.azure.com", "deployment": "d", "api_version": "2024-06-01"})
        secret = None

    class Box:
        def open(self, _):  # noqa: ANN001, ANN202
            return {"api_key": "k"}

    llm, error = build_llm(settings, Box(), Row())
    assert error is None
    http = llm._client._client
    assert http.follow_redirects is False
    assert isinstance(http._transport._pool._network_backend, PublicOnlyBackend)
    assert llm.name == provider
