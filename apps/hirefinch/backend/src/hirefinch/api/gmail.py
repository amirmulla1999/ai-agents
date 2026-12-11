"""Connect Gmail for job alerts with Google sign-in (read-only), as an alternative to an IMAP app password.

The consent request starts with a CSRF-protected POST, which returns Google's URL and sets a short-lived
signed cookie with the OAuth state, the PKCE verifier and the user's id. The callback accepts only the
same signed-in user and the same state, so nobody can attach their mailbox to another account.
"""

from __future__ import annotations

import secrets

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from ..connectors import gmail_reader
from ..errors import ServiceError
from ..net import FetchError
from ..security import google_oidc
from ..services import integrations as integ
from .deps import DB, RT, CurrentUser

router = APIRouter(prefix="/api/integrations/gmail", tags=["integrations"])
COOKIE = "hirefinch_gmail_oauth"
COOKIE_PATH = "/api/integrations/gmail"
SALT = "hirefinch-gmail-oauth"


def redirect_uri(rt) -> str:  # noqa: ANN001
    return f"{rt.settings.public_url.rstrip('/')}{COOKIE_PATH}/callback"


@router.post("/start")
async def gmail_start(user: CurrentUser, db: DB, rt: RT) -> JSONResponse:
    if not await rt.limiter.hit(f"gmail-connect:{user.id}", 10, 3600):
        raise ServiceError("rate_limited", "too many attempts; try again later", 429)
    client = await integ.google_client(db, rt.box)
    if client is None:
        raise ServiceError("unavailable", "Google sign-in is not set up on this server; use IMAP with an app password", 409)
    url, state = google_oidc.start_gmail(client[0], redirect_uri(rt), gmail_reader.SCOPE, user.email)
    signed = URLSafeTimedSerializer(rt.settings.secret, salt=SALT).dumps({**state, "uid": user.id})
    response = JSONResponse({"url": url})
    # Lax: the browser comes back from Google with a top-level navigation.
    response.set_cookie(COOKIE, signed, max_age=600, httponly=True, secure=rt.settings.cookie_secure, samesite="lax",
                        path=COOKIE_PATH)
    return response


@router.get("/callback")
async def gmail_callback(request: Request, user: CurrentUser, db: DB, rt: RT, code: str = "", state: str = "",
                         error: str = "") -> RedirectResponse:
    base = f"{rt.settings.public_url.rstrip('/')}/integrations"

    def done(result: str) -> RedirectResponse:
        response = RedirectResponse(f"{base}?gmail={result}", 303)
        response.delete_cookie(COOKIE, path=COOKIE_PATH)
        return response

    if error or not code:
        return done("cancelled")
    try:
        saved = URLSafeTimedSerializer(rt.settings.secret, salt=SALT).loads(request.cookies.get(COOKIE, ""), max_age=600)
    except (BadSignature, SignatureExpired):
        return done("expired")
    if saved.get("uid") != user.id or not secrets.compare_digest(str(saved.get("state", "")), state):
        return done("state")
    client = await integ.google_client(db, rt.box)
    if client is None:
        return done("unavailable")
    fetcher = gmail_reader.api_fetcher(rt.fetcher)
    try:
        refresh = await google_oidc.exchange_offline(fetcher.post_form, code=code, client_id=client[0],
                                                     client_secret=client[1], redirect_uri=redirect_uri(rt),
                                                     verifier=str(saved["verifier"]), scope=gmail_reader.SCOPE)
        token = await gmail_reader.access_token(fetcher, client_id=client[0], client_secret=client[1], refresh_token=refresh)
        email = await gmail_reader.profile_email(fetcher, token)
    except (google_oidc.GoogleAuthError, gmail_reader.GmailAuthError):
        return done("denied")
    except FetchError:
        return done("failed")
    old = await integ.get_row(db, user.id, "imap")
    previous = rt.box.open(old.secret).get("refresh_token") if old is not None and old.config.get("provider") == "gmail_oauth" else None
    await integ.save_gmail_alerts(db, rt.box, user.id, email, refresh)
    from .settings import enable_source_for

    await enable_source_for(db, user.id, rt.settings.mock_enabled, "gmail")
    await db.commit()
    if previous and previous != refresh:
        await gmail_reader.revoke(fetcher, previous)
    return done("connected")


@router.post("/disconnect")
async def gmail_disconnect(user: CurrentUser, db: DB, rt: RT) -> dict:
    row = await integ.get_row(db, user.id, "imap")
    if row is None or row.config.get("provider") != "gmail_oauth":
        return {"disconnected": False}
    refresh = rt.box.open(row.secret).get("refresh_token")
    await integ.delete(db, user.id, "imap")
    await db.commit()
    revoked = bool(refresh) and await gmail_reader.revoke(gmail_reader.api_fetcher(rt.fetcher), refresh)
    return {"disconnected": True, "revoked": revoked}
