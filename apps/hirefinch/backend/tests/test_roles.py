"""HIREFINCH_ROLE: the API never runs the scheduler, the worker serves only health checks."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from hirefinch import app as app_module
from hirefinch.app import create_app


@pytest.fixture
def started(monkeypatch):
    calls: list[str] = []

    async def fake_run_forever(rt, stop):  # noqa: ANN001
        calls.append("scheduler")
        await stop.wait()

    async def fake_recover(db, *, older_than=None):  # noqa: ANN001
        calls.append("recover")
        return 0

    monkeypatch.setattr(app_module, "run_forever", fake_run_forever)
    monkeypatch.setattr(app_module, "recover_incomplete", fake_recover)
    return calls


async def _serve(settings, runtime, role: str) -> list[int]:
    settings.role = role
    app = create_app(settings, runtime=runtime)
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
            codes = [(await c.get(p)).status_code for p in ("/healthz", "/readyz", "/api/auth/csrf")]
    return codes


async def test_api_never_runs_the_scheduler(settings, runtime, started):
    settings.scheduler_enabled = True
    codes = await _serve(settings, runtime, "api")
    assert codes == [200, 200, 200] and started == []


async def test_worker_runs_the_scheduler_and_serves_only_health(settings, runtime, started):
    settings.scheduler_enabled = True
    codes = await _serve(settings, runtime, "worker")
    assert codes == [200, 200, 404] and started == ["recover", "scheduler"]


async def test_all_does_both(settings, runtime, started):
    settings.scheduler_enabled = True
    codes = await _serve(settings, runtime, "all")
    assert codes == [200, 200, 200] and started == ["recover", "scheduler"]
