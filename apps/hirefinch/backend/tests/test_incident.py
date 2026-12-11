"""Privacy contact on the notice, and the incident tools of docs/breach-runbook.md."""

from __future__ import annotations

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import func, select

from hirefinch.db import AppUser, AuditEvent, UserSession
from hirefinch.security.crypto import SecretBox
from hirefinch.services.incident import reencrypt_secrets, sign_out_everyone

from .conftest import make_user


async def test_the_privacy_contact_is_public_and_optional(app, runtime):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as anon:
        assert (await anon.get("/api/privacy/contact")).json() == {"email": None}
        runtime.settings.privacy_contact_email = "privacy@example.com"
        response = await anon.get("/api/privacy/contact")
    assert response.status_code == 200 and response.json() == {"email": "privacy@example.com"}


async def test_signing_everyone_out_counts_first_then_ends_every_session(client, runtime):
    assert (await client.get("/api/saved-searches")).status_code == 200
    async with runtime.sessionmaker() as db:
        assert await sign_out_everyone(db) == {"sessions": 1}  # a dry run changes nothing
        await db.commit()
    assert (await client.get("/api/saved-searches")).status_code == 200

    async with runtime.sessionmaker() as db:
        assert await sign_out_everyone(db, api_keys=True, apply=True) == {"sessions": 1, "api_keys": 0}
        await db.commit()
        assert await db.scalar(select(func.count()).select_from(UserSession)) == 0
        assert await db.scalar(select(AuditEvent.id).where(AuditEvent.action == "security.sign_out_all"))
    assert (await client.get("/api/saved-searches")).status_code == 401


async def test_secrets_move_to_the_new_key_and_unreadable_ones_are_left_alone(sessionmaker):
    old, new, lost = (Fernet.generate_key().decode() for _ in range(3))
    ids = [await make_user(sessionmaker, f"user{i}@example.com") for i in range(2)]
    async with sessionmaker() as db:
        (await db.get(AppUser, ids[0])).totp_secret = SecretBox(old).seal({"secret": "ABC"})
        (await db.get(AppUser, ids[1])).totp_secret = SecretBox(lost).seal({"secret": "XYZ"})
        await db.commit()

    box = SecretBox(f"{new},{old}")  # newest first, the old key kept until this has run
    async with sessionmaker() as db:
        before = (await db.get(AppUser, ids[0])).totp_secret
        assert await reencrypt_secrets(db, box) == {"reencrypted": 1, "unreadable": [f"app_user#{ids[1]}"]}
        assert (await db.get(AppUser, ids[0])).totp_secret == before  # dry run
        await reencrypt_secrets(db, box, apply=True)
        await db.commit()
    async with sessionmaker() as db:
        assert SecretBox(new).open((await db.get(AppUser, ids[0])).totp_secret) == {"secret": "ABC"}  # old key retired
        assert SecretBox(lost).open((await db.get(AppUser, ids[1])).totp_secret) == {"secret": "XYZ"}  # untouched
