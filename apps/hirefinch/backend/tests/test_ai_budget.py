"""The daily limit on AI requests: counted per user and UTC day, AI-only actions answer 429, everything
else carries on without AI."""

from __future__ import annotations

from datetime import UTC, datetime

from agents_core.llm.testing import ScriptedLLM

from hirefinch.security.ratelimit import MemoryLimiter
from hirefinch.services import ai_budget
from hirefinch.services.ai_budget import BudgetedLLM, BudgetExceeded, next_reset, reserve, used_today


async def test_requests_are_counted_up_to_the_limit():
    limiter = MemoryLimiter()
    assert [await reserve(limiter, 7, 3) for _ in range(5)] == [True, True, True, False, False]
    assert await used_today(limiter, 7) == 3  # refused requests are not counted
    assert await used_today(limiter, 8) == 0  # per user


async def test_no_limit_still_counts():
    limiter = MemoryLimiter()
    assert all([await reserve(limiter, 7, 0) for _ in range(4)])
    assert await used_today(limiter, 7) == 4


async def test_a_new_utc_day_starts_again(monkeypatch):
    limiter = MemoryLimiter()
    monkeypatch.setattr(ai_budget, "utcnow", lambda: datetime(2026, 12, 11, 23, 59, tzinfo=UTC))
    assert await reserve(limiter, 7, 1) and not await reserve(limiter, 7, 1)
    monkeypatch.setattr(ai_budget, "utcnow", lambda: datetime(2026, 12, 12, 0, 1, tzinfo=UTC))
    assert await reserve(limiter, 7, 1)
    assert next_reset(datetime(2026, 12, 11, 23, 59, tzinfo=UTC)) == datetime(2026, 12, 12, tzinfo=UTC)


async def test_the_wrapper_refuses_without_calling_the_provider():
    inner = ScriptedLLM(text_reply="hi")
    llm = BudgetedLLM(inner, MemoryLimiter(), 7, 1)
    assert await llm.complete([]) == "hi" and llm.name == "scripted"
    try:
        await llm.complete([])
    except BudgetExceeded as exc:
        assert "resets in about" in str(exc) and exc.limit == 1
    else:
        raise AssertionError("the second request should be refused")
    assert len(inner.calls) == 1


async def test_ai_only_actions_answer_429_and_usage_is_shown(client, runtime, settings):
    settings.ai_daily_requests = 2
    runtime.llm_override = ScriptedLLM()
    body = {"text": "Built the payments service in Java", "role": "Backend Engineer", "facts": ""}
    try:
        statuses = [(await client.post("/api/resume-builder/improve-bullet", json=body)).status_code for _ in range(3)]
        assert 429 not in statuses[:2] and statuses[2] == 429
        refused = await client.post("/api/resume-builder/improve-bullet", json=body)
        assert refused.json()["error"] == "ai_budget" and "resets in about" in refused.json()["message"]
        usage = (await client.get("/api/ai-usage")).json()
        assert usage["used"] == 2 and usage["limit"] == 2 and usage["resets_at"].endswith("+00:00")
        test = (await client.post("/api/integrations/llm/test")).json()
        assert test["ok"] is False and "AI limit" in test["message"]
    finally:
        runtime.llm_override = None


async def test_the_assistant_carries_on_without_ai_when_the_limit_is_reached(client, runtime, settings, user_id):
    settings.ai_daily_requests = 1
    assert await reserve(runtime.limiter, user_id, 1)  # today's one request is used
    llm = ScriptedLLM([{"tool": None, "reply": "Hello from the model."}])
    runtime.llm_override = llm
    try:
        cid = (await client.post("/api/assistant/conversations")).json()["id"]
        reply = (await client.post(f"/api/assistant/conversations/{cid}/messages", json={"text": "what can you do?"})).json()
    finally:
        runtime.llm_override = None
    assert llm.calls == []
    assert "AI limit" in str(reply["messages"][-1])
