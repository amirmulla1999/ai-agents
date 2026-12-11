"""Tools for a security incident (docs/breach-runbook.md): sign everyone out, and re-encrypt stored secrets
with a new key so the old one can be retired.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..db import ApiToken, AppUser, PlatformSetting, UserIntegration, UserSession
from ..security.crypto import SecretBox
from .audit import record

# Every column holding a SecretBox token.
ENCRYPTED = ((UserIntegration, "secret"), (PlatformSetting, "secret"), (AppUser, "totp_secret"))


async def sign_out_everyone(db: AsyncSession, *, api_keys: bool = False, apply: bool = False) -> dict[str, int]:
    """End every browser session (and, with ``api_keys``, every extension key). Without ``apply`` it only counts."""
    counts = {"sessions": int(await db.scalar(select(func.count()).select_from(UserSession)) or 0)}
    if api_keys:
        counts["api_keys"] = int(await db.scalar(select(func.count()).select_from(ApiToken)) or 0)
    if apply:
        await db.execute(delete(UserSession))
        if api_keys:
            await db.execute(delete(ApiToken))
        await record(db, None, "security.sign_out_all", f"signed everyone out: {counts}", actor="admin", level="warning")
    return counts


async def reencrypt_secrets(db: AsyncSession, box: SecretBox, *, apply: bool = False) -> dict[str, Any]:
    """Re-encrypt every stored secret with the newest key in ``box`` (keys listed newest first).

    A value no configured key can open is reported, never changed. Without ``apply`` nothing is written.
    """
    done, unreadable = 0, []
    for model, column in ENCRYPTED:
        rows = (await db.scalars(select(model).where(getattr(model, column).is_not(None)))).all()
        for row in rows:
            try:
                rotated = box.rotate(getattr(row, column))
            except Exception:  # noqa: BLE001 (InvalidToken: no configured key opens it)
                unreadable.append(f"{model.__tablename__}#{row.id}")
                continue
            if apply:
                setattr(row, column, rotated)
            done += 1
    if apply:
        await record(db, None, "security.reencrypt", f"re-encrypted {done} stored secrets with the newest key",
                     actor="admin", level="warning", details={"unreadable": unreadable})
    return {"reencrypted": done, "unreadable": unreadable}
