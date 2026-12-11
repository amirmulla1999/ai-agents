"""A daily limit on AI requests per user.

Every request to the user's AI provider goes through ``BudgetedLLM``, which counts it in the shared rate
limiter (Redis when ``HIREFINCH_REDIS_URL`` is set, otherwise this process's memory) under one key per user
and UTC day, before sending it. Over the limit it raises ``BudgetExceeded``, an ``LLMError``, so every caller
already falls back to its non-AI path: scheduled runs keep going without AI, and AI-only actions answer 429
with when the limit resets.

Not in the database on purpose: the caller may hold SQLite's only write lock while it waits for the AI, and
a second transaction would wait for that lock. Without Redis the count starts again when the API restarts,
which is fine for a guard against runaway use.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from agents_core.llm import LLMError, LLMProvider, Message

from ..db import utcnow

DAY = 86_400
UNLIMITED = 10**9  # with no limit, requests are still counted for the Account page


class BudgetExceeded(LLMError):
    def __init__(self, limit: int, now: datetime | None = None) -> None:
        now = now or utcnow()
        self.limit, self.resets_at = limit, next_reset(now)
        hours = max(1, round((self.resets_at - now).total_seconds() / 3600))
        super().__init__(f"today's AI limit of {limit} requests is used up; it resets in about {hours} "
                         f"hour{'s' if hours != 1 else ''} (midnight UTC)")


def next_reset(now: datetime) -> datetime:
    return now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)


def _key(user_id: int, now: datetime | None = None) -> str:
    return f"ai-day:{user_id}:{(now or utcnow()).astimezone(UTC):%Y-%m-%d}"


async def reserve(limiter: Any, user_id: int, limit: int) -> bool:
    """Count one request for today if the user is under ``limit`` (0: no limit)."""
    return await limiter.hit(_key(user_id), limit or UNLIMITED, DAY)


async def used_today(limiter: Any, user_id: int) -> int:
    return await limiter.count(_key(user_id), DAY)


class BudgetedLLM(LLMProvider):
    """The user's provider, with each request counted against their daily limit."""

    def __init__(self, inner: LLMProvider, limiter: Any, user_id: int, limit: int) -> None:
        self.inner, self.limiter, self.user_id, self.limit = inner, limiter, user_id, limit
        self.name = inner.name

    async def complete(self, messages: Sequence[Message], *, json_output: bool = False) -> str:
        if not await reserve(self.limiter, self.user_id, self.limit):
            raise BudgetExceeded(self.limit)
        return await self.inner.complete(messages, json_output=json_output)
