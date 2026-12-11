"""Read job-alert emails through the Gmail API, for users who connect Gmail with Google sign-in.

* Scope ``gmail.readonly`` only: the API cannot change, send or delete mail with it.
* Only messages from the alert senders, received within the recency window, are listed and opened.
* The refresh token is stored encrypted (``SecretBox``); each run trades it for a short-lived access
  token. Calls go through ``SafeFetcher`` (https, allow-listed Google hosts, public addresses, size
  limits); redirects never carry the token.

``gmail.readonly`` is a Google *restricted* scope. A self-hosted install that uses its own OAuth
client (in Testing mode, with its users added as test users) works without review; a public
deployment needs Google's OAuth verification and a security assessment.
"""

from __future__ import annotations

import base64
from datetime import date, timedelta

from ..net import FetchError, SafeFetcher

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
HOSTS = frozenset({"gmail.googleapis.com", "oauth2.googleapis.com"})
PAGE_SIZE = 100


class GmailAuthError(RuntimeError):
    """The refresh token no longer works (revoked, expired, or the scope was removed)."""


def api_fetcher(fetcher: SafeFetcher) -> SafeFetcher:
    clone = fetcher.with_hosts(set(HOSTS))
    clone.min_interval = 0.05  # an authenticated API with its own quota, not a website to be polite to
    return clone


async def access_token(fetcher: SafeFetcher, *, client_id: str, client_secret: str, refresh_token: str) -> str:
    response = await fetcher.post_form(TOKEN_URL, {"client_id": client_id, "client_secret": client_secret,
                                                   "refresh_token": refresh_token, "grant_type": "refresh_token"})
    if response.status_code in (400, 401):
        raise GmailAuthError("Gmail access was revoked or has expired; connect Gmail again in Integrations")
    if response.status_code >= 400:
        raise FetchError(f"Google token endpoint returned HTTP {response.status_code}", retryable=True)
    body = response.json()
    if SCOPE not in str(body.get("scope", SCOPE)).split():
        raise GmailAuthError("Gmail read access was not granted; connect Gmail again and allow reading email")
    return str(body["access_token"])


async def _get(fetcher: SafeFetcher, url: str, token: str, params: dict | None = None, max_bytes: int = 5 * 1024 * 1024):
    response = await fetcher.get(url, params=params, headers={"Authorization": f"Bearer {token}"}, max_bytes=max_bytes)
    if response.status_code in (401, 403):
        raise GmailAuthError("Gmail refused the request; connect Gmail again in Integrations")
    if response.status_code >= 400:
        raise FetchError(f"Gmail API returned HTTP {response.status_code}", status=response.status_code)
    return response.json()


async def profile_email(fetcher: SafeFetcher, token: str) -> str:
    return str((await _get(fetcher, f"{API}/profile", token)).get("emailAddress", "")).lower()


def search_query(senders: list[str], since: date) -> str:
    # after: is inclusive of that day in the account's time zone; one extra day covers the difference.
    after = (since - timedelta(days=1)).strftime("%Y/%m/%d")
    return f"from:({' OR '.join(senders)}) after:{after}"


async def alert_messages(fetcher: SafeFetcher, token: str, senders: list[str], since: date, *, limit: int,
                         max_bytes: int) -> tuple[list[bytes], list[str]]:
    """The raw RFC 822 bytes of the newest alert emails (at most ``limit``)."""
    ids: list[str] = []
    page: str | None = None
    while len(ids) < limit:
        params = {"q": search_query(senders, since), "maxResults": str(min(PAGE_SIZE, limit - len(ids)))}
        if page:
            params["pageToken"] = page
        listing = await _get(fetcher, f"{API}/messages", token, params)
        ids += [str(m["id"]) for m in listing.get("messages") or [] if str(m.get("id", "")).isalnum()]
        page = listing.get("nextPageToken")
        if not page:
            break
    raws: list[bytes] = []
    warnings: list[str] = []
    for message_id in ids[:limit]:
        try:
            data = await _get(fetcher, f"{API}/messages/{message_id}", token, {"format": "raw"},
                              max_bytes=max_bytes * 4 // 3 + 4096)
        except FetchError as exc:
            if "larger than" in str(exc):
                warnings.append("skipped an oversized alert email")
                continue
            raise
        raw = base64.urlsafe_b64decode(str(data.get("raw", "")) + "=" * (-len(str(data.get("raw", ""))) % 4))
        if len(raw) > max_bytes:
            warnings.append("skipped an oversized alert email")
            continue
        raws.append(raw)
    return raws, warnings


async def revoke(fetcher: SafeFetcher, refresh_token: str) -> bool:
    """Best effort: tell Google to drop the grant when the user disconnects."""
    try:
        response = await fetcher.post_form(REVOKE_URL, {"token": refresh_token})
    except FetchError:
        return False
    return response.status_code == 200
