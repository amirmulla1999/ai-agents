"""Saved searches with daily alerts, follow-up reminders on unanswered applications, and the offer stage."""

from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select

from hirefinch.db import Application, FollowUp, JobPosting, JobSource, JobStatus, NotificationOutbox, utcnow
from hirefinch.domain import RawJob
from hirefinch.scheduler import DEFAULT_TASKS
from hirefinch.services import reminders
from hirefinch.services import settings_store as store
from hirefinch.services.jobs import ensure_sources, ingest

from .conftest import make_user, signed_in

JD = "Build services in Java and Kafka. Hybrid, Pune."


async def _jobs(urt, *keys: str) -> dict[str, int]:
    pay = {"paid": " Salary: 40-50 LPA.", "low": " Salary: 5-8 LPA."}
    async with urt.sessionmaker() as db:
        await ensure_sources(db, urt.user_id)
        source = await db.scalar(select(JobSource).where(JobSource.key == "mock", JobSource.user_id == urt.user_id))
        raws = [RawJob(posted_at=date.today(), external_id=k, url=f"https://jobs.example.com/{k}", title=f"Engineer {k}",
                       company=f"{k} Co", description=JD + pay.get(k, ""), location="Pune", apply_method="mock")
                for k in keys]
        stats = await ingest(db, urt.settings, source, raws, await store.get_preferences(db, urt.user_id))
        await db.commit()
        rows = (await db.scalars(select(JobPosting).where(JobPosting.id.in_(stats.new_ids)))).all()
        return {r.external_id: r.id for r in rows}


async def _applied(urt, job_id: int, days_ago: int) -> None:
    async with urt.sessionmaker() as db:
        job = await db.get(JobPosting, job_id)
        job.status = JobStatus.APPLIED
        db.add(Application(user_id=urt.user_id, job_id=job_id, route="manual", mode="supervised",
                           submitted_at=utcnow() - timedelta(days=days_ago)))
        await db.commit()


async def _outbox(urt, kind: str) -> list[NotificationOutbox]:
    async with urt.sessionmaker() as db:
        return list((await db.scalars(select(NotificationOutbox).where(
            NotificationOutbox.user_id == urt.user_id, NotificationOutbox.kind == kind))).all())


async def _other(app, sessionmaker):
    await make_user(sessionmaker, "meera.iyer@example.com")
    return await signed_in(app, "meera.iyer@example.com")


# ---------------------------------------------------------------- saved searches


async def test_saved_searches_are_named_checked_and_private(client, app, sessionmaker):
    made = await client.post("/api/saved-searches", json={"name": " Pune Java ", "filters": {"q": "java", "location": "Pune"}})
    assert made.status_code == 201, made.text
    search = made.json()
    assert search["name"] == "Pune Java" and search["filters"] == {"q": "java", "location": "Pune"} and not search["notify"]
    assert (await client.post("/api/saved-searches", json={"name": "Pune Java", "filters": {}})).status_code == 409
    # Filters are checked as the Jobs page checks them; unknown keys are refused, not stored.
    assert (await client.post("/api/saved-searches", json={"name": "x", "filters": {"min_score": 500}})).status_code == 422
    assert (await client.post("/api/saved-searches", json={"name": "x", "filters": {"user_id": 2}})).status_code == 422
    assert (await client.patch(f"/api/saved-searches/{search['id']}", json={"notify": True})).json()["notify"] is True

    other = await _other(app, sessionmaker)
    assert (await other.get("/api/saved-searches")).json() == []
    assert (await other.patch(f"/api/saved-searches/{search['id']}", json={"notify": False})).status_code == 404
    assert (await other.delete(f"/api/saved-searches/{search['id']}")).status_code == 404
    await other.aclose()

    assert (await client.delete(f"/api/saved-searches/{search['id']}")).status_code == 204
    assert (await client.get("/api/saved-searches")).json() == []


async def test_a_saved_search_emails_new_matches_once_a_day(client, urt):
    await _jobs(urt, "before")  # found before the search was saved: not news
    made = (await client.post("/api/saved-searches",
                              json={"name": "Well paid", "filters": {"min_salary": 20}, "notify": True})).json()
    ids = await _jobs(urt, "paid", "low", "unlisted")
    today = date.today()
    async with urt.sessionmaker() as db:
        assert await reminders.saved_search_alerts(db, urt.settings, urt.user_id, today) == 1
        assert await reminders.saved_search_alerts(db, urt.settings, urt.user_id, today) == 0  # once a day
        await db.commit()
    [mail] = await _outbox(urt, "saved_search")
    assert "Well paid" in mail.subject
    assert f"/jobs/{ids['paid']}" in mail.body and f"/jobs/{ids['unlisted']}" in mail.body
    assert f"/jobs/{ids['low']}" not in mail.body and "Engineer before" not in mail.body

    async with urt.sessionmaker() as db:  # the next day, nothing new: no email
        assert await reminders.saved_search_alerts(db, urt.settings, urt.user_id, today + timedelta(days=1)) == 0
    assert len(await _outbox(urt, "saved_search")) == 1
    assert made["id"]


# ---------------------------------------------------------------- follow-ups


async def test_follow_up_reminders_are_made_once_and_can_be_snoozed(client, app, sessionmaker, urt):
    ids = await _jobs(urt, "quiet", "fresh", "answered")
    await _applied(urt, ids["quiet"], days_ago=8)
    await _applied(urt, ids["fresh"], days_ago=2)
    await _applied(urt, ids["answered"], days_ago=9)
    async with urt.sessionmaker() as db:
        (await db.get(JobPosting, ids["answered"])).status = JobStatus.INTERVIEW_SCHEDULED
        await db.commit()

    for expected in (1, 0):  # running again changes nothing
        async with urt.sessionmaker() as db:
            assert await reminders.follow_ups(db, urt.settings, urt.user_id, 7, utcnow()) == expected
            await db.commit()
    async with urt.sessionmaker() as db:
        assert [f.job_id for f in (await db.scalars(select(FollowUp))).all()] == [ids["quiet"]]
    [mail] = await _outbox(urt, "follow_up")
    assert "Engineer quiet" in mail.subject and f"/jobs/{ids['quiet']}" in mail.body

    [shown] = (await client.get("/api/follow-ups")).json()
    assert shown["job_id"] == ids["quiet"]
    other = await _other(app, sessionmaker)
    assert (await other.post(f"/api/follow-ups/{shown['id']}/dismiss")).status_code == 404
    assert (await other.get("/api/follow-ups")).json() == []
    await other.aclose()

    assert (await client.post(f"/api/follow-ups/{shown['id']}/snooze", json={"days": 3})).status_code == 200
    assert (await client.get("/api/follow-ups")).json() == []
    async with urt.sessionmaker() as db:  # due again after the snooze, and reminded again
        assert await reminders.follow_ups(db, urt.settings, urt.user_id, 7, utcnow() + timedelta(days=4)) == 1
        await db.commit()
    assert (await client.post(f"/api/follow-ups/{shown['id']}/dismiss")).status_code == 200
    async with urt.sessionmaker() as db:  # a month on, only the other application is due; the dismissed one stays quiet
        assert await reminders.follow_ups(db, urt.settings, urt.user_id, 7, utcnow() + timedelta(days=30)) == 1
        await db.commit()
    subjects = [m.subject for m in await _outbox(urt, "follow_up")]
    assert sum("Engineer quiet" in s for s in subjects) == 2 and sum("Engineer fresh" in s for s in subjects) == 1


async def test_follow_ups_can_be_switched_off(urt):
    ids = await _jobs(urt, "quiet")
    await _applied(urt, ids["quiet"], days_ago=20)
    async with urt.sessionmaker() as db:
        assert await reminders.follow_ups(db, urt.settings, urt.user_id, 0, utcnow()) == 0
    assert await _outbox(urt, "follow_up") == []


# ---------------------------------------------------------------- offers


async def test_recording_an_offer_moves_the_job_and_reminds_before_the_deadline(client, urt):
    ids = await _jobs(urt, "offer", "new")
    await _applied(urt, ids["offer"], days_ago=20)
    deadline = date.today() + timedelta(days=1)
    body = {"pay": 3200000, "currency": "INR", "period": "year", "deadline": deadline.isoformat(), "notes": "Ask about joining bonus"}

    assert (await client.put(f"/api/jobs/{ids['new']}/offer", json=body)).status_code == 409  # never applied
    assert (await client.put(f"/api/jobs/{ids['offer']}/offer", json={**body, "currency": "rupees"})).status_code == 422
    saved = await client.put(f"/api/jobs/{ids['offer']}/offer", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["status"] == "offer" and saved.json()["offer"]["pay"] == 3200000
    got = (await client.get(f"/api/jobs/{ids['offer']}/offer")).json()
    assert got["offer"]["deadline"] == deadline.isoformat() and got["offer"]["notes"] == "Ask about joining bonus"
    # An offer counts as an application in the tracker.
    tracked = {a["job_id"]: a["job_status"] for a in (await client.get("/api/applications")).json()}
    assert tracked[ids["offer"]] == "offer"

    for expected in (1, 0):  # once per deadline
        async with urt.sessionmaker() as db:
            assert await reminders.offer_deadlines(db, urt.settings, urt.user_id, date.today()) == expected
            await db.commit()
    [mail] = await _outbox(urt, "offer_deadline")
    assert "tomorrow" in mail.subject and "joining bonus" in mail.body

    accepted = await client.post(f"/api/jobs/{ids['offer']}/status", json={"status": "accepted"})
    assert accepted.status_code == 200 and accepted.json()["status"] == "accepted"
    assert (await client.post(f"/api/jobs/{ids['new']}/status", json={"status": "accepted"})).status_code == 409


async def test_someone_elses_offer_is_not_found(client, app, sessionmaker, urt):
    ids = await _jobs(urt, "offer")
    await _applied(urt, ids["offer"], days_ago=3)
    other = await _other(app, sessionmaker)
    assert (await other.get(f"/api/jobs/{ids['offer']}/offer")).status_code == 404
    assert (await other.put(f"/api/jobs/{ids['offer']}/offer", json={"pay": 1})).status_code == 404
    await other.aclose()


async def test_the_reminders_task_runs_on_a_schedule(urt):
    assert DEFAULT_TASKS["reminders"] == 60
    assert await reminders.run(urt) == "0 follow-ups, 0 offer deadlines, 0 saved-search emails"
