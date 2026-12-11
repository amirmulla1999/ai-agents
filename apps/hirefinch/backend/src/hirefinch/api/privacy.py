"""Your data: download everything kept about you (deleting the account is POST /api/auth/delete-account), and
the published contact for privacy questions and complaints."""

from __future__ import annotations

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask

from ..db import utcnow
from ..errors import ServiceError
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
