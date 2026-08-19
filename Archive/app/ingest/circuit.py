"""Per-source circuit breaker.

When a source starts failing (rate-limited, 5xx, network errors), we stop
hammering it for a cooldown window and let the fallback chain take over. This is
what turns "the primary got shut down mid-run" from an outage into a shrug.

States: closed (normal) -> open (tripped, short-circuit) -> half-open (one probe)
"""
from __future__ import annotations

import time
from enum import Enum


class State(str, Enum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    def __init__(self, fail_threshold: int, cooldown_seconds: float) -> None:
        self._threshold = fail_threshold
        self._cooldown = cooldown_seconds
        self._failures = 0
        self._state = State.CLOSED
        self._opened_at = 0.0

    @property
    def state(self) -> State:
        # Lazily transition OPEN -> HALF_OPEN once the cooldown has elapsed.
        if self._state is State.OPEN and (time.monotonic() - self._opened_at) >= self._cooldown:
            self._state = State.HALF_OPEN
        return self._state

    def allow(self) -> bool:
        """Should we attempt a request right now?"""
        return self.state is not State.OPEN

    def record_success(self) -> None:
        self._failures = 0
        self._state = State.CLOSED

    def record_failure(self) -> None:
        self._failures += 1
        if self._state is State.HALF_OPEN or self._failures >= self._threshold:
            self._state = State.OPEN
            self._opened_at = time.monotonic()

    def snapshot(self) -> dict:
        return {
            "state": self.state.value,
            "failures": self._failures,
            "cooldown_remaining": max(
                0.0,
                round(self._cooldown - (time.monotonic() - self._opened_at), 1),
            ) if self._state is State.OPEN else 0.0,
        }
