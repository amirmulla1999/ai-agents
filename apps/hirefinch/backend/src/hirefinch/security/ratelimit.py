"""Fixed-window rate limits for sign-in, sign-up and reset endpoints.

With ``HIREFINCH_REDIS_URL`` set, counters live in Redis and are shared by every backend instance.
Without it (or if Redis is unreachable) an in-process counter is used, which is correct for a single
instance. Failed sign-ins are counted here too (``services/accounts.py``): per account and address, and per
account from every address with a higher limit.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict, deque

log = logging.getLogger(__name__)


class MemoryLimiter:
    SWEEP_EVERY = 1000  # calls between clean-ups, so keys for visitors long gone do not pile up

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._windows: dict[str, int] = {}
        self._calls = 0

    def _sweep(self, now: float) -> None:
        for key in [k for k, hits in self._hits.items() if not hits or now - hits[-1] > self._windows.get(k, 0)]:
            self._hits.pop(key, None)
            self._windows.pop(key, None)

    async def hit(self, key: str, limit: int, window: int) -> bool:
        now = time.monotonic()
        self._calls += 1
        if self._calls % self.SWEEP_EVERY == 0:
            self._sweep(now)
        self._windows[key] = max(window, self._windows.get(key, 0))
        hits = self._hits[key]
        while hits and now - hits[0] > window:
            hits.popleft()
        if len(hits) >= limit:
            return False
        hits.append(now)
        return True

    async def count(self, key: str, window: int) -> int:
        """Hits on ``key`` in the last ``window`` seconds, without counting one."""
        hits = self._hits.get(key)
        if not hits:
            return 0
        now = time.monotonic()
        return sum(1 for t in hits if now - t <= window)

    async def blocked(self, key: str, limit: int, window: int) -> bool:
        """Whether ``key`` has used its ``limit`` in the last ``window`` seconds, without counting a hit."""
        return await self.count(key, window) >= limit

    def clear(self) -> None:
        self._hits.clear()
        self._windows.clear()


class RedisLimiter:
    def __init__(self, url: str) -> None:
        import redis.asyncio as redis

        self._redis = redis.from_url(url, socket_timeout=2, socket_connect_timeout=2)
        self._fallback = MemoryLimiter()

    async def hit(self, key: str, limit: int, window: int) -> bool:
        bucket = f"hirefinch:rl:{key}:{int(time.time() // window)}"
        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                count, _ = await pipe.incr(bucket).expire(bucket, window).execute()
        except Exception as exc:  # Redis down: keep protecting, per instance
            log.warning("rate limiter falling back to memory: %s", exc.__class__.__name__)
            return await self._fallback.hit(key, limit, window)
        return int(count) <= limit

    async def count(self, key: str, window: int) -> int:
        bucket = f"hirefinch:rl:{key}:{int(time.time() // window)}"
        try:
            return int(await self._redis.get(bucket) or 0)
        except Exception as exc:
            log.warning("rate limiter falling back to memory: %s", exc.__class__.__name__)
            return await self._fallback.count(key, window)

    async def blocked(self, key: str, limit: int, window: int) -> bool:
        return await self.count(key, window) >= limit

    def clear(self) -> None:
        self._fallback.clear()


def build_limiter(redis_url: str | None) -> MemoryLimiter | RedisLimiter:
    return RedisLimiter(redis_url) if redis_url else MemoryLimiter()
