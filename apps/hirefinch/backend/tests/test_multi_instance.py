"""Running more than one instance: leases, partial failures, stale submissions, health, logs and limits."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import timedelta

from sqlalchemy import select, update

from hirefinch import scheduler
from hirefinch.db import ScheduledTask, utcnow
from hirefinch.logs import JsonFormatter, request_id
from hirefinch.security.ratelimit import MemoryLimiter


async def _due(runtime, key: str) -> None:
    await scheduler.ensure_tasks(runtime)
    async with runtime.sessionmaker() as db:
        await db.execute(update(ScheduledTask).values(next_run_at=utcnow() + timedelta(days=1)))
        await db.execute(update(ScheduledTask).where(ScheduledTask.key == key).values(next_run_at=utcnow() - timedelta(minutes=1)))
        await db.commit()


async def test_a_long_run_keeps_renewing_its_lease(runtime, monkeypatch):
    await _due(runtime, "reconcile")
    monkeypatch.setattr(scheduler, "RENEW_EVERY", timedelta(seconds=0.05))
    seen = []

    async def slow(rt, key):  # noqa: ANN001, ANN202
        for _ in range(3):
            await asyncio.sleep(0.08)
            async with rt.sessionmaker() as db:
                seen.append((await db.scalar(select(ScheduledTask).where(ScheduledTask.key == key))).lease_until)
        return "done"

    monkeypatch.setattr(scheduler, "run_task", slow)
    await scheduler.tick(runtime)
    assert len(set(seen)) >= 2  # moved forward while running
    async with runtime.sessionmaker() as db:
        task = await db.scalar(select(ScheduledTask).where(ScheduledTask.key == "reconcile"))
        assert task.lease_until is None and task.last_status == "ok"


async def test_a_task_where_some_users_failed_is_not_ok(runtime, monkeypatch):
    await _due(runtime, "digest")
    monkeypatch.setattr(scheduler, "active_user_ids", lambda rt: asyncio.sleep(0, result=[1, 2]))

    async def for_user(rt, user_id):  # noqa: ANN001, ANN202
        return user_id

    monkeypatch.setattr(runtime, "for_user", for_user, raising=False)

    async def digest(urt):  # noqa: ANN001, ANN202
        if urt == 2:
            raise RuntimeError("smtp down")
        return "queued"

    monkeypatch.setattr(scheduler, "_digest", digest)
    await scheduler.tick(runtime)
    async with runtime.sessionmaker() as db:
        task = await db.scalar(select(ScheduledTask).where(ScheduledTask.key == "digest"))
        assert task.last_status == "partial" and "u2: failed" in task.last_error


async def test_scheduler_health_reports_overdue_and_stuck_tasks(app, runtime):
    await scheduler.ensure_tasks(runtime)
    async with runtime.sessionmaker() as db:
        await db.execute(update(ScheduledTask).values(next_run_at=utcnow() + timedelta(minutes=5), lease_until=None))
        await db.commit()
    import httpx

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        assert (await c.get("/healthz/scheduler")).status_code == 200
        async with runtime.sessionmaker() as db:
            await db.execute(update(ScheduledTask).where(ScheduledTask.key == "outbox")
                             .values(next_run_at=utcnow() - timedelta(hours=2)))
            await db.execute(update(ScheduledTask).where(ScheduledTask.key == "discovery")
                             .values(lease_until=utcnow() - timedelta(minutes=1)))
            await db.commit()
        r = await c.get("/healthz/scheduler")
        assert r.status_code == 503
        problems = " ".join(r.json()["problems"])
        assert "outbox: overdue" in problems and "discovery: lease expired" in problems


async def test_requests_carry_an_id_into_the_logs(app):
    import httpx

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        mine = await c.get("/healthz", headers={"X-Request-ID": "trace-123"})
        made = await c.get("/healthz", headers={"X-Request-ID": "bad id\\nwith newline"})
    assert mine.headers["x-request-id"] == "trace-123"
    assert made.headers["x-request-id"] != "bad id\\nwith newline" and len(made.headers["x-request-id"]) == 32


def test_json_log_lines():
    token = request_id.set("abc")
    try:
        record = logging.LogRecord("hirefinch.x", logging.WARNING, __file__, 1, "hello %s", ("world",), None)
        record.request_id = request_id.get()
        line = json.loads(JsonFormatter().format(record))
    finally:
        request_id.reset(token)
    assert line["message"] == "hello world" and line["level"] == "WARNING" and line["request_id"] == "abc"


async def test_the_memory_limiter_forgets_old_visitors(monkeypatch):
    limiter = MemoryLimiter()
    monkeypatch.setattr(MemoryLimiter, "SWEEP_EVERY", 5)
    for i in range(4):
        await limiter.hit(f"login:10.0.0.{i}", 5, 0)  # a zero-second window: stale at once
    await asyncio.sleep(0.01)
    await limiter.hit("login:fresh", 5, 60)  # the fifth call sweeps
    assert set(limiter._hits) == {"login:fresh"}


async def test_a_failed_task_emails_the_administrators_once_a_day(runtime, user_id, monkeypatch):
    from hirefinch.db import NotificationOutbox

    async def broken(rt, key):  # noqa: ANN001, ANN202
        raise RuntimeError("database is locked")

    monkeypatch.setattr(scheduler, "run_task", broken)
    for _ in range(2):
        await _due(runtime, "reconcile")
        await scheduler.tick(runtime)
    async with runtime.sessionmaker() as db:
        mails = (await db.scalars(select(NotificationOutbox).where(NotificationOutbox.kind == "ops_alert"))).all()
    assert len(mails) == 1 and mails[0].user_id == user_id  # the superadmin, once
    assert "reconcile" in mails[0].subject and "database is locked" in mails[0].body
