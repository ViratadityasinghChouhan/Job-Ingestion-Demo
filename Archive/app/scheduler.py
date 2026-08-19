"""Background ingestion loop.

Runs a full pipeline sweep on a slow interval with jitter, so the schedule
itself isn't a metronome a source could pattern-match. Fully in-process (an
asyncio task) — no external scheduler/broker needed for a single-service demo.
"""
from __future__ import annotations

import asyncio
import logging
import random

from .config import settings
from .ingest.pipeline import Pipeline

log = logging.getLogger("ingest.scheduler")


class Scheduler:
    def __init__(self, pipeline: Pipeline) -> None:
        self._pipeline = pipeline
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="ingest-scheduler")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    async def _loop(self) -> None:
        if settings.ingest_on_startup:
            await self._safe_run()
        while not self._stop.is_set():
            delay = self._next_delay()
            log.info("next ingestion in %.0fs", delay)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=delay)
                return  # stop was signalled
            except asyncio.TimeoutError:
                await self._safe_run()

    async def _safe_run(self) -> None:
        try:
            await self._pipeline.run()
        except Exception:  # noqa: BLE001 - the loop must survive any run failure
            log.exception("ingestion run crashed; will retry next interval")

    @staticmethod
    def _next_delay() -> float:
        base = settings.ingest_interval_seconds
        jitter = base * settings.ingest_interval_jitter
        return max(5.0, base + random.uniform(-jitter, jitter))
