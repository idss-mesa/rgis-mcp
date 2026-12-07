"""Client-side politeness (DESIGN.md D9): one token bucket and one semaphore for EDAC.

Every allow-listed GSToRE base (gstore.edacnm.org and its rgis.unm.edu/gstoredev proxy,
and the pre-move gstore.unm.edu and rgis.unm.edu/gstore) reaches EDAC's one GSToRE
(RESEARCH.md E2, E29), so there is **one shared bucket**, not one per host:
``upstream.requests_per_second`` (default 1) with ``upstream.burst`` (default 3) and
``upstream.max_concurrency`` requests in flight (default 2), counted from send until the
body has been read. A 429 blocks the bucket for its ``Retry-After``. A total wait
(slot, bucket and block) longer than ``upstream.max_wait_s`` fails fast with
``rate_limited`` instead of stalling a tool call.

Adapted from ``idss-mesa/ameriflux-mcp`` ``ameriflux/ratelimit.py`` (MIT; see NOTICE).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from rgis_mcp.errors import ToolError


@dataclass
class _Bucket:
    capacity: float
    rate: float
    tokens: float
    updated: float
    blocked_until: float = 0.0


class RateLimiter:
    """A token bucket plus a concurrency semaphore, shared by every upstream request."""

    def __init__(
        self,
        *,
        requests_per_second: float,
        burst: int,
        max_concurrency: int,
        max_wait_s: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._clock = clock
        self._sleep = sleep
        self.max_wait_s = max_wait_s
        self._bucket = _Bucket(
            capacity=float(burst), rate=requests_per_second, tokens=float(burst), updated=clock()
        )
        self._semaphore = asyncio.Semaphore(max_concurrency)
        #: Serializes token accounting so concurrent waiters never overdraw the bucket.
        self._lock = asyncio.Lock()

    def _refill(self, now: float) -> None:
        bucket = self._bucket
        bucket.tokens = min(bucket.capacity, bucket.tokens + (now - bucket.updated) * bucket.rate)
        bucket.updated = now

    def _too_long(self, wait: float) -> ToolError:
        return ToolError(
            "rate_limited",
            "rgis-mcp is pacing its requests to EDAC GSToRE; wait before retrying.",
            details={"retryAfterSeconds": round(max(wait, 0.0), 2)},
        )

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        """Wait for a concurrency slot and a token, then allow one request.

        ``max_wait_s`` bounds the whole wait (queueing for a slot, for the bucket, and
        any ``Retry-After`` block); past it the call fails fast with ``rate_limited``.
        The slot is held until the ``async with`` body (send and body read) finishes.
        """
        deadline = self._clock() + self.max_wait_s
        try:
            await asyncio.wait_for(self._semaphore.acquire(), timeout=self.max_wait_s)
        except TimeoutError:
            raise self._too_long(self.max_wait_s) from None
        try:
            await self._acquire(deadline)
            yield
        finally:
            self._semaphore.release()

    async def _acquire(self, deadline: float) -> None:
        remaining = max(deadline - self._clock(), 0.0)
        try:
            await asyncio.wait_for(self._lock.acquire(), timeout=remaining)
        except TimeoutError:
            raise self._too_long(remaining) from None
        try:
            bucket = self._bucket
            while True:
                now = self._clock()
                self._refill(now)
                # Re-checked after every sleep: a 429 penalty may have arrived meanwhile.
                wait = max(0.0, bucket.blocked_until - now)
                if bucket.tokens < 1.0 - 1e-9:
                    wait = max(wait, (1.0 - bucket.tokens) / bucket.rate)
                if wait <= 0:
                    bucket.tokens -= 1.0
                    return
                if now + wait > deadline:
                    raise self._too_long(wait)
                await self._sleep(wait)
        finally:
            self._lock.release()

    def penalize(self, retry_after_s: float) -> None:
        """After a 429, block the bucket until ``now + retry_after_s``."""
        bucket = self._bucket
        bucket.blocked_until = max(bucket.blocked_until, self._clock() + max(retry_after_s, 0.0))

    @property
    def tokens(self) -> float:
        """Tokens available now (for status reports)."""
        self._refill(self._clock())
        return round(self._bucket.tokens, 2)


__all__ = ["RateLimiter"]
