"""Async token-bucket rate limiter.

One bucket per source. Smooths our request rate to something a human-scale
client could plausibly produce, instead of firing a burst the moment work
arrives — bursts are one of the cheapest automation tells to detect.
"""
from __future__ import annotations

import asyncio
import time


class TokenBucket:
    def __init__(self, capacity: int, refill_per_sec: float) -> None:
        self._capacity = max(1, capacity)
        self._refill = max(0.01, refill_per_sec)
        self._tokens = float(self._capacity)
        self._updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self, tokens: float = 1.0) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                elapsed = now - self._updated
                self._updated = now
                self._tokens = min(self._capacity, self._tokens + elapsed * self._refill)
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return
                deficit = tokens - self._tokens
                wait = deficit / self._refill
            await asyncio.sleep(wait)
