"""Job alerts read through the Gmail API after Google sign-in (read-only), with a fake Google."""

from __future__ import annotations

import base64
from datetime import date
from email.message import EmailMessage
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from hirefinch.connectors import gmail_reader
from hirefinch.connectors.base import ConnectorAuthError, SourceContext
from hirefinch.connectors.job_alerts import JobAlertsConnector
from hirefinch.domain import Preferences
from hirefinch.net import SafeFetcher

ALERT_HTML = ('<html><body><a href="https://www.linkedin.com/comm/jobs/view/4012345678/?trackingId=abc">Senior Backend Engineer</a>'
              "<p>Example Fintech · Bengaluru, Karnataka, India (Hybrid)</p></body></html>")


def raw_alert() -> str:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = "LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>", "me@gmail.com", "Jobs"
    msg["Date"] = "Thu, 10 Dec 2026 09:00:00 +0530"
    msg.set_content("see html")
    msg.add_alternative(ALERT_HTML, subtype="html")
    return base64.urlsafe_b64encode(bytes(msg)).decode().rstrip("=")


class FakeGoogle:
    """Token, revoke and the read-only Gmail endpoints; records every call."""

    def __init__(self, *, refresh_ok: bool = True, scope: str = gmail_reader.SCOPE) -> None:
        self.calls: list[httpx.Request] = []
        self.refresh_ok, self.scope = refresh_ok, scope
        self.revoked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        url = str(request.url).split("?")[0]
        if url == gmail_reader.TOKEN_URL:
            form = parse_qs(request.content.decode())
            if form["grant_type"] == ["authorization_code"]:
                assert form["code"] == ["good-code"] and form["code_verifier"][0]
                return httpx.Response(200, json={"access_token": "at-1", "refresh_token": "rt-new", "scope": self.scope})
            if not self.refresh_ok:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": "at-2", "scope": self.scope})
        if url == gmail_reader.REVOKE_URL:
            self.revoked.append(parse_qs(request.content.decode())["token"][0])
            return httpx.Response(200)
        assert request.method == "GET" and request.headers["authorization"].startswith("Bearer at-")
        if url == f"{gmail_reader.API}/profile":
            return httpx.Response(200, json={"emailAddress": "Me@Gmail.com"})
        if url == f"{gmail_reader.API}/messages":
            return httpx.Response(200, json={"messages": [{"id": "m1"}, {"id": "../evil"}]})
        if url == f"{gmail_reader.API}/messages/m1":
            assert request.url.params["format"] == "raw"
            return httpx.Response(200, json={"id": "m1", "raw": raw_alert()})
        raise AssertionError(f"unexpected call {request.method} {request.url}")


async def public(host: str) -> list[str]:
    return ["142.250.0.1"]


def fetcher(google: FakeGoogle) -> SafeFetcher:
    return SafeFetcher(httpx.AsyncClient(transport=httpx.MockTransport(google)), allowed_hosts=frozenset(),
                       user_agent="t", min_interval=0, resolver=public, max_retries=0)


def ctx(settings, google: FakeGoogle, **credentials) -> SourceContext:
    creds = {"provider": "gmail_oauth", "email": "me@gmail.com", "refresh_token": "rt-1",
             "oauth_client_id": "cid.apps.googleusercontent.com", "oauth_client_secret": "cs", **credentials}
    return SourceContext(settings=settings, fetcher=fetcher(google), preferences=Preferences(max_posting_age_days=3),
                         config={"sites": ["linkedin", "naukri"]}, credentials=creds)


async def test_gmail_alerts_become_jobs_read_only(settings):
    google = FakeGoogle()
    result = await JobAlertsConnector().fetch(ctx(settings, google))
    assert [j.title for j in result.jobs] == ["Senior Backend Engineer"]
    assert result.jobs[0].company == "Example Fintech" and result.jobs[0].url == "https://www.linkedin.com/jobs/view/4012345678/"
    listing = next(c for c in google.calls if str(c.url).split("?")[0].endswith("/messages"))
    query = listing.url.params["q"]
    assert query.startswith("from:(") and "linkedin.com" in query and "naukri.com" in query and "indeed" not in query
    assert "after:" in query
    # Only the token exchange is a POST; mail is only read, and the odd message id is never requested.
    assert {c.method for c in google.calls if c.url.host == "gmail.googleapis.com"} == {"GET"}
    assert not any("evil" in str(c.url) for c in google.calls)


async def test_revoked_or_narrowed_access_asks_to_reconnect(settings):
    with pytest.raises(ConnectorAuthError, match="connect Gmail again"):
        await JobAlertsConnector().fetch(ctx(settings, FakeGoogle(refresh_ok=False)))
    with pytest.raises(ConnectorAuthError, match="not granted"):
        await JobAlertsConnector().fetch(ctx(settings, FakeGoogle(scope="openid email")))
    with pytest.raises(ConnectorAuthError, match="administrator"):
        await JobAlertsConnector().fetch(ctx(settings, FakeGoogle(), oauth_client_secret=""))


async def _enable_google(app, runtime) -> None:
    from hirefinch.services import integrations as integ

    async with runtime.sessionmaker() as db:
        await integ.platform_save(db, runtime.settings, runtime.box, "google_oauth",
                                  {"client_id": "cid.apps.googleusercontent.com"}, {"client_secret": "cs"}, 1)
        await db.commit()


async def test_connect_gmail_with_google_sign_in(app, runtime, client, sessionmaker):
    assert (await client.post("/api/integrations/gmail/start")).status_code == 409  # not set up on this server
    assert (await client.get("/api/integrations")).json()["gmail_oauth_available"] is False
    await _enable_google(app, runtime)
    google = FakeGoogle()
    runtime.fetcher = fetcher(google)

    start = await client.post("/api/integrations/gmail/start")
    assert start.status_code == 200
    query = parse_qs(urlsplit(start.json()["url"]).query)
    assert query["scope"] == [gmail_reader.SCOPE] and query["access_type"] == ["offline"]
    assert query["code_challenge_method"] == ["S256"] and query["redirect_uri"][0].endswith("/api/integrations/gmail/callback")
    state = query["state"][0]

    bad = await client.get("/api/integrations/gmail/callback", params={"code": "good-code", "state": "forged"})
    assert bad.status_code == 303 and bad.headers["location"].endswith("/integrations?gmail=state")

    await client.post("/api/integrations/gmail/start")  # a new attempt: new state, new cookie
    query = parse_qs(urlsplit((await client.post("/api/integrations/gmail/start")).json()["url"]).query)
    ok = await client.get("/api/integrations/gmail/callback", params={"code": "good-code", "state": query["state"][0]})
    assert ok.headers["location"].endswith("/integrations?gmail=connected"), ok.headers["location"]
    assert state != query["state"][0]

    view = (await client.get("/api/integrations")).json()
    imap = view["integrations"]["imap"]
    assert imap["config"] == {"provider": "gmail_oauth", "email": "me@gmail.com"} and imap["secrets_set"] == ["refresh_token"]
    assert "rt-new" not in str(view) and view["gmail_oauth_available"] is True

    async with sessionmaker() as db:  # each discovery run gets the platform client with the stored token
        urt = await runtime.for_user(db, (await client.get("/api/auth/me")).json()["user"]["id"])
    assert urt.credentials["job_alerts"]["refresh_token"] == "rt-new"
    assert urt.credentials["job_alerts"]["oauth_client_id"] == "cid.apps.googleusercontent.com"

    # A Gmail connection cannot be forged through the plain settings form.
    forged = await client.put("/api/integrations/imap", json={"config": {"provider": "gmail_oauth", "email": "x@gmail.com"},
                                                              "secrets": {"refresh_token": "stolen"}})
    assert forged.status_code == 422

    gone = await client.post("/api/integrations/gmail/disconnect")
    assert gone.json() == {"disconnected": True, "revoked": True} and google.revoked == ["rt-new"]
    assert (await client.get("/api/integrations")).json()["integrations"]["imap"]["configured"] is False


async def test_the_consent_cookie_works_only_for_the_user_who_started(app, runtime, client, sessionmaker):
    from .conftest import make_user, signed_in

    await _enable_google(app, runtime)
    runtime.fetcher = fetcher(FakeGoogle())
    start = await client.post("/api/integrations/gmail/start")
    state = parse_qs(urlsplit(start.json()["url"]).query)["state"][0]
    cookie = start.cookies.get("hirefinch_gmail_oauth") or client.cookies.get("hirefinch_gmail_oauth")
    assert cookie

    await make_user(sessionmaker, "other.person@example.com")
    other = await signed_in(app, "other.person@example.com")
    other.cookies.set("hirefinch_gmail_oauth", cookie, path="/api/integrations/gmail")
    r = await other.get("/api/integrations/gmail/callback", params={"code": "good-code", "state": state})
    assert r.headers["location"].endswith("/integrations?gmail=state")
    assert (await other.get("/api/integrations")).json()["integrations"]["imap"]["configured"] is False
    await other.aclose()


def test_search_query_covers_the_window():
    assert gmail_reader.search_query(["linkedin.com"], date(2026, 12, 8)) == "from:(linkedin.com) after:2026/12/07"
