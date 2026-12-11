"""Tell the administrators when background work fails, by email through the outbox.

At most one email per task a day (the outbox's dedupe key), so a task failing every two minutes does not
flood anyone. An uptime check on /healthz/scheduler still covers the case this cannot: the scheduler
itself not running.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import AppUser, UserStatus, utcnow
from ..notifications.outbox import enqueue


async def alert_admins(db: AsyncSession, key: str, subject: str, body: str) -> int:
    admins = (await db.scalars(select(AppUser.id).where(AppUser.role == "superadmin",
                                                        AppUser.status == UserStatus.ACTIVE))).all()
    for admin_id in admins:
        await enqueue(db, admin_id, "ops_alert", f"ops-{key}-{utcnow():%Y%m%d}", subject, body)
    return len(admins)
