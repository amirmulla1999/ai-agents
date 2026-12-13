"""Consent per purpose: asked separately, refusable, withdrawable, and enforced where the data is used."""

import re

import httpx
from agents_core.llm.testing import ScriptedLLM
from sqlalchemy import delete, select

from .conftest import PASSWORD, make_user
from hirefinch.db import AppUser, AuditEvent, UserConsent
from hirefinch.domain import SelfIdentification
from hirefinch.services import consent
from hirefinch.services.settings_store import get_profile


async def _forget_answers(sessionmaker, user_id: int) -> None:
    """An account from before consent was asked per purpose: nothing answered yet."""
    async with sessionmaker() as db:
        await db.execute(delete(UserConsent).where(UserConsent.user_id == user_id))
        await db.commit()


async def _anon(app) -> httpx.AsyncClient:  # noqa: ANN001
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    c.headers["x-csrf-token"] = (await c.get("/api/auth/csrf")).json()["csrf_token"]
    return c


async def test_sign_up_records_only_the_choices_ticked(app, sessionmaker):
    async with app.router.lifespan_context(app):
        c = await _anon(app)
        r = await c.post("/api/auth/register", json={"email": "new@example.com", "password": PASSWORD, "consent": True,
                                                     "choices": {"ai": True}})
        assert r.status_code == 202, r.text
        token = re.search(r"token=([\w-]+)", r.json()["dev_link"]).group(1)
        assert (await c.post("/api/auth/verify-email", json={"token": token})).status_code == 200
        assert (await c.post("/api/auth/login", json={"email": "new@example.com", "password": PASSWORD})).status_code == 200
        purposes = {p["purpose"]: p for p in (await c.get("/api/account/consents")).json()["purposes"]}
        await c.aclose()
    assert purposes["service"]["required"] and purposes["service"]["granted"] is True
    assert purposes["ai"]["granted"] is True and purposes["ai"]["notice_version"] == consent.NOTICE_VERSION
    assert purposes["self_id"]["granted"] is None  # not asked yet: the web app asks after sign-in
    assert all(p["text"] and p["without"] for p in purposes.values())


async def test_no_ai_call_without_consent(runtime, sessionmaker, user_id):
    await _forget_answers(sessionmaker, user_id)
    runtime.llm_override = ScriptedLLM([])
    async with sessionmaker() as db:
        urt = await runtime.for_user(db, user_id)
        assert urt.llm is None and "Privacy choices" in urt.llm_error
        await consent.decide(db, user_id, "ai", True, source="prompt")
        await db.commit()
        assert (await runtime.for_user(db, user_id)).llm is not None
        await consent.decide(db, user_id, "ai", False, source="settings")
        await db.commit()
        assert (await runtime.for_user(db, user_id)).llm is None


async def test_equal_opportunity_answers_need_consent_and_go_when_it_is_withdrawn(client, sessionmaker, user_id):
    await _forget_answers(sessionmaker, user_id)
    profile = (await client.get("/api/profile")).json()["profile"]
    profile["self_identification"] = {**profile["self_identification"], "gender": "Woman", "date_of_birth": "1995-04-02"}
    r = await client.put("/api/profile", json=profile)
    assert r.status_code == 409 and r.json()["error"] == "consent_required"

    assert (await client.put("/api/account/consents/self_id", json={"granted": True, "source": "prompt"})).status_code == 200
    assert (await client.put("/api/profile", json=profile)).status_code == 200
    async with sessionmaker() as db:
        assert (await consent.usable_profile(db, user_id)).self_identification.gender == "Woman"

    r = await client.put("/api/account/consents/self_id", json={"granted": False})
    assert {p["purpose"]: p["granted"] for p in r.json()["purposes"]}["self_id"] is False
    async with sessionmaker() as db:
        assert (await get_profile(db, user_id)).self_identification == SelfIdentification()  # erased, not just hidden
        actions = set(await db.scalars(select(AuditEvent.action).where(AuditEvent.user_id == user_id)))
    assert {"consent.granted", "consent.withdrawn", "consent.erased"} <= actions


async def test_answers_stored_before_consent_was_asked_stay_unused(sessionmaker):
    uid = await make_user(sessionmaker, "early@example.com")
    async with sessionmaker() as db:
        from hirefinch.services.settings_store import save_profile

        p = await get_profile(db, uid)
        await save_profile(db, uid, p.model_copy(update={"self_identification": SelfIdentification(gender="Man")}))
        await db.commit()
    await _forget_answers(sessionmaker, uid)
    async with sessionmaker() as db:
        assert (await consent.usable_profile(db, uid)).self_identification == SelfIdentification()
        assert (await get_profile(db, uid)).self_identification.gender == "Man"  # kept until they answer


async def test_the_service_itself_and_unknown_purposes_cannot_be_toggled(client):
    assert (await client.put("/api/account/consents/service", json={"granted": False})).status_code == 409
    assert (await client.put("/api/account/consents/marketing", json={"granted": True})).status_code == 404
    assert (await client.put("/api/account/consents/ai", json={"granted": True, "source": "signup"})).status_code == 422


async def test_consents_are_in_the_data_download(sessionmaker, settings, user_id):
    from hirefinch.services.data_export import collect

    async with sessionmaker() as db:
        assert (await db.get(AppUser, user_id)) is not None
        data = await collect(db, user_id)
    assert {row["purpose"] for row in data["user_consent"]} == set(consent.OPTIONAL)


async def test_decision_times_say_they_are_utc(client):
    """SQLite drops the timezone; the API must not, or browsers read the time as local."""
    await client.put("/api/account/consents/ai", json={"granted": True, "source": "settings"})
    purposes = (await client.get("/api/account/consents")).json()["purposes"]
    times = [p["decided_at"] for p in purposes if p["decided_at"]]
    assert times and all(t.endswith("+00:00") for t in times)
