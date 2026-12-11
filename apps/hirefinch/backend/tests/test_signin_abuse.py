"""Failed sign-ins are counted per account and address, two-factor challenges work once, and the actions
that call the AI have a per-user limit."""

from __future__ import annotations

import time
from datetime import timedelta

import httpx
from sqlalchemy import select, update

from hirefinch.db import AuditEvent, AuthToken, utcnow
from hirefinch.security import totp
from hirefinch.services.accounts import ACCOUNT_MAX_FAILED, CHALLENGE_TRIES, MAX_FAILED

PASSWORD = "correct-horse-battery-staple"
EMAIL = "riya.sharma@example.com"
JOB = {"title": "Java Developer", "company": "Example Bank", "url": "https://careers.example-bank.example/jobs/42",
       "description": "Requirements\n- 3+ years of experience\n- Java, Spring Boot, Microservices, Kafka, MySQL"}


async def visitor(app, ip: str = "203.0.113.10") -> httpx.AsyncClient:  # noqa: ANN001
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(ip, 40000)), base_url="http://test")
    c.headers["x-csrf-token"] = (await c.get("/api/auth/csrf")).json()["csrf_token"]
    return c


async def sign_in(c: httpx.AsyncClient, password: str = PASSWORD) -> httpx.Response:
    return await c.post("/api/auth/login", json={"email": EMAIL, "password": password})


def code(secret: str, offset: int = 0) -> str:
    return totp._code(secret, int(time.time() // 30) + offset)


async def enable_2fa(client: httpx.AsyncClient) -> str:
    secret = (await client.post("/api/auth/2fa/setup")).json()["secret"]
    assert (await client.post("/api/auth/2fa/enable", json={"code": code(secret)})).status_code == 200
    return secret


# ---------------------------------------------------------------- failed sign-ins


async def test_wrong_passwords_stop_only_that_address(app, user_id):
    async with app.router.lifespan_context(app):
        attacker = await visitor(app, "198.51.100.7")
        for _ in range(MAX_FAILED):
            assert (await sign_in(attacker, "wrong-password-xx")).status_code == 401
        assert (await sign_in(attacker)).status_code == 429  # even the right password waits, from there
        owner = await visitor(app, "203.0.113.10")
        assert (await sign_in(owner)).status_code == 200  # the owner, elsewhere, is not locked out


async def test_guessing_from_many_addresses_pauses_the_account(app, user_id, sessionmaker):
    async with app.router.lifespan_context(app):
        per_address = MAX_FAILED - 1
        addresses = -(-ACCOUNT_MAX_FAILED // per_address)
        for n in range(addresses):
            c = await visitor(app, f"198.51.100.{n + 1}")
            for _ in range(per_address):
                await sign_in(c, "wrong-password-xx")
        assert (await sign_in(await visitor(app, "203.0.113.99"))).status_code == 429
        async with sessionmaker() as db:
            events = (await db.scalars(select(AuditEvent).where(AuditEvent.action == "account.locked"))).all()
        assert len(events) == 1


async def test_unknown_emails_lock_nothing(app, user_id):
    async with app.router.lifespan_context(app):
        c = await visitor(app)
        for _ in range(MAX_FAILED + 2):
            await c.post("/api/auth/login", json={"email": "nobody@example.com", "password": "wrong-password-xx"})
        assert (await sign_in(c)).status_code == 200


# ---------------------------------------------------------------- two-factor challenges


async def test_a_challenge_signs_in_once(app, client):
    async with app.router.lifespan_context(app):
        secret = await enable_2fa(client)
        c = await visitor(app)
        challenge = (await sign_in(c)).json()["challenge"]
        ok = await c.post("/api/auth/login/2fa", json={"challenge": challenge, "code": code(secret, 1)})
        assert ok.status_code == 200
        again = await (await visitor(app, "203.0.113.11")).post(
            "/api/auth/login/2fa", json={"challenge": challenge, "code": code(secret, -1)})
        assert again.status_code == 401 and again.json()["error"] == "bad_challenge"


async def test_wrong_codes_spend_the_challenge(app, client):
    async with app.router.lifespan_context(app):
        secret = await enable_2fa(client)
        c = await visitor(app)
        challenge = (await sign_in(c)).json()["challenge"]
        for _ in range(CHALLENGE_TRIES):
            r = await c.post("/api/auth/login/2fa", json={"challenge": challenge, "code": "000001"})
            assert r.status_code == 401
        assert "sign in again" in r.json()["message"]
        late = await c.post("/api/auth/login/2fa", json={"challenge": challenge, "code": code(secret, 1)})
        assert late.status_code == 401 and late.json()["error"] == "bad_challenge"
        fresh = (await sign_in(c)).json()["challenge"]  # a new password sign-in gives a new challenge
        assert (await c.post("/api/auth/login/2fa", json={"challenge": fresh, "code": code(secret, 1)})).status_code == 200


async def test_challenges_expire_are_replaced_and_cannot_be_made_up(app, client, sessionmaker):
    async with app.router.lifespan_context(app):
        secret = await enable_2fa(client)
        c = await visitor(app)
        made_up = await c.post("/api/auth/login/2fa", json={"challenge": "x" * 43, "code": code(secret, 1)})
        assert made_up.status_code == 401
        first = (await sign_in(c)).json()["challenge"]
        second = (await sign_in(c)).json()["challenge"]
        replaced = await c.post("/api/auth/login/2fa", json={"challenge": first, "code": code(secret, 1)})
        assert replaced.status_code == 401  # only the latest challenge counts
        async with sessionmaker() as db:
            await db.execute(update(AuthToken).where(AuthToken.purpose == "login_2fa")
                             .values(expires_at=utcnow() - timedelta(seconds=1)))
            await db.commit()
        expired = await c.post("/api/auth/login/2fa", json={"challenge": second, "code": code(secret, 1)})
        assert expired.status_code == 401 and expired.json()["error"] == "expired"


async def test_wrong_codes_count_towards_the_address_limit(app, client):
    async with app.router.lifespan_context(app):
        await enable_2fa(client)
        c = await visitor(app)
        wrong = 0
        while wrong < MAX_FAILED:
            challenge = (await sign_in(c)).json()["challenge"]
            for _ in range(min(CHALLENGE_TRIES - 1, MAX_FAILED - wrong)):
                await c.post("/api/auth/login/2fa", json={"challenge": challenge, "code": "000001"})
                wrong += 1
        assert (await sign_in(c)).status_code == 429
        assert (await sign_in(await visitor(app, "203.0.113.12"))).json()["two_factor_required"]


# ---------------------------------------------------------------- AI actions


async def test_ai_actions_have_a_per_user_limit(app, client, user_id):
    from hirefinch.api.jobs import PROCESS_PER_HOUR, TAILOR_PER_HOUR

    async with app.router.lifespan_context(app):
        job_id = (await client.post("/api/jobs/import", json=JOB)).json()["id"]
        limiter = app.state.runtime.limiter
        for _ in range(TAILOR_PER_HOUR):
            await limiter.hit(f"tailor:{user_id}", TAILOR_PER_HOUR, 3600)
        for _ in range(PROCESS_PER_HOUR):
            await limiter.hit(f"process:{user_id}", PROCESS_PER_HOUR, 3600)
        for _ in range(6):
            await limiter.hit(f"advance-now:{user_id}", 6, 3600)
        for path in (f"/api/jobs/{job_id}/tailor", f"/api/jobs/{job_id}/process", "/api/automation/advance"):
            r = await client.post(path)
            assert r.status_code == 429, (path, r.text)
        assert (await client.post("/api/jobs/999999/tailor")).status_code == 404  # someone else's or no job: no hint
