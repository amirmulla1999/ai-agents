"""Your data: download everything kept about you (deleting the account is POST /api/auth/delete-account), your
consent for each purpose, and the published contact for privacy questions and complaints."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from starlette.background import BackgroundTask

from ..db import AppUser, utcnow
from ..db.base import aware
from ..errors import ServiceError
from ..services import consent
from ..services.audit import record
from ..services.data_export import build_zip
from .deps import DB, RT, CurrentUser

router = APIRouter(prefix="/api", tags=["privacy"])

EXPORTS_PER_HOUR = 3


@router.get("/privacy/contact")
async def privacy_contact(rt: RT) -> JSONResponse:
    """Public: the privacy notice shows it to anyone, signed in or not."""
    email = str(rt.settings.privacy_contact_email) if rt.settings.privacy_contact_email else None
    return JSONResponse({"email": email}, headers={"Cache-Control": "public, max-age=300"})


@router.get("/account/export")
async def export_my_data(db: DB, rt: RT, user: CurrentUser) -> FileResponse:
    if not await rt.limiter.hit(f"data-export:{user.id}", EXPORTS_PER_HOUR, 3600):
        raise ServiceError("rate_limited", f"you can download your data {EXPORTS_PER_HOUR} times an hour; try again later", 429)
    path = await build_zip(db, rt.settings, user.id)
    await record(db, user.id, "account.export", "downloaded a copy of your data", actor="user")
    await db.commit()
    return FileResponse(path, media_type="application/zip", filename=f"hirefinch-data-{utcnow():%Y-%m-%d}.zip",
                        headers={"Cache-Control": "no-store"}, background=BackgroundTask(path.unlink, missing_ok=True))


class ConsentBody(BaseModel):
    granted: bool
    source: Literal["prompt", "settings"] = "settings"


async def _consents(db: DB, user_id: int) -> dict:
    rows = await consent.answers(db, user_id)
    user = await db.get(AppUser, user_id)
    out = []
    for p in consent.PURPOSES.values():
        row = rows.get(p.key)
        if p.required:
            granted, at, version = True, user.consent_at if user else None, None
        else:
            granted, at, version = (row.granted, row.decided_at, row.notice_version) if row else (None, None, None)
        out.append({"purpose": p.key, "title": p.title, "text": p.text, "without": p.without, "required": p.required,
                    "granted": granted, "decided_at": aware(at).isoformat() if at else None, "notice_version": version})
    return {"notice_version": consent.NOTICE_VERSION, "purposes": out}


@router.get("/account/consents")
async def my_consents(db: DB, user: CurrentUser) -> dict:
    """Each purpose with your answer: true, false, or null when you have not been asked yet."""
    return await _consents(db, user.id)


@router.put("/account/consents/{purpose}")
async def set_consent(purpose: str, body: ConsentBody, db: DB, user: CurrentUser) -> dict:
    await consent.decide(db, user.id, purpose, body.granted, source=body.source)
    await db.commit()
    return await _consents(db, user.id)
