"""Fixes from the user-facing review: job filters, export, sources switched on with their connection, summaries."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select

from hirefinch.db import JobPosting, JobSource, JobStatus
from hirefinch.domain import RawJob
from hirefinch.services import settings_store as store
from hirefinch.services.jobs import ensure_sources, ingest

JD = "Build services in Java and Kafka. Hybrid, Pune."


async def _jobs(urt) -> dict[str, int]:
    async with urt.sessionmaker() as db:
        await ensure_sources(db, urt.user_id)
        source = await db.scalar(select(JobSource).where(JobSource.key == "mock", JobSource.user_id == urt.user_id))
        raws = [RawJob(posted_at=date.today(), external_id=k, url=f"https://jobs.example.com/{k}", title=f"Engineer {k}",
                       company=f"{k} Co", description=JD + pay, location="Pune", apply_method="mock")
                for k, pay in (("paid", " Salary: 40-50 LPA."), ("low", " Salary: 5-8 LPA."), ("unlisted", ""))]
        stats = await ingest(db, urt.settings, source, raws, await store.get_preferences(db, urt.user_id))
        await db.commit()
        rows = (await db.scalars(select(JobPosting).where(JobPosting.id.in_(stats.new_ids)))).all()
        return {r.external_id: r.id for r in rows}


async def test_min_salary_keeps_jobs_that_publish_no_pay(client, urt):
    ids = await _jobs(urt)
    found = {j["id"] for j in (await client.get("/api/jobs?min_salary=20")).json()["items"]}
    assert ids["paid"] in found and ids["unlisted"] in found and ids["low"] not in found


async def test_dismissed_jobs_stay_hidden_with_duplicates_shown(client, urt):
    ids = await _jobs(urt)
    async with urt.sessionmaker() as db:
        (await db.get(JobPosting, ids["low"])).status = JobStatus.WITHDRAWN
        await db.commit()
    found = {j["id"] for j in (await client.get("/api/jobs?include_duplicates=true")).json()["items"]}
    assert ids["low"] not in found and ids["paid"] in found


async def test_export_follows_the_filters_on_screen(client, urt):
    await _jobs(urt)
    text = (await client.get("/api/jobs/export.csv?company=paid")).text
    assert "paid Co" in text and "low Co" not in text and "unlisted Co" not in text


async def test_saving_a_job_search_key_switches_its_source_on(client, urt):
    async with urt.sessionmaker() as db:
        await ensure_sources(db, urt.user_id)
        await db.commit()
    r = await client.put("/api/integrations/jooble", json={"config": {}, "secrets": {"api_key": "k-123456"}})
    assert r.status_code == 200, r.text
    async with urt.sessionmaker() as db:
        jooble = await db.scalar(select(JobSource).where(JobSource.user_id == urt.user_id, JobSource.key == "jooble"))
        assert jooble.enabled


async def test_dashboard_says_when_no_source_is_on(client, urt):
    async with urt.sessionmaker() as db:
        await ensure_sources(db, urt.user_id)
        for s in (await db.scalars(select(JobSource).where(JobSource.user_id == urt.user_id))).all():
            s.enabled = False
        await db.commit()
    warnings = [w["message"] for w in (await client.get("/api/dashboard")).json()["warnings"]]
    assert any("No job sources are switched on" in w for w in warnings)
    assert any("No target roles yet" in w for w in warnings)  # a new account, no resume yet
    run = (await client.post("/api/automation/run")).json()
    assert any("No job sources are switched on" in e for e in run["errors"])


async def test_send_summary_now_always_queues_one(client):
    first = (await client.post("/api/notifications/digest")).json()
    second = (await client.post("/api/notifications/digest")).json()
    assert first["queued"] and second["queued"]
