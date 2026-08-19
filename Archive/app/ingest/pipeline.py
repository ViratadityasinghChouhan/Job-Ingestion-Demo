"""Ingestion orchestrator.

Walks the enabled sources in priority order. Each source is guarded by its own
circuit breaker and rate limiter. Results are deduped by stable id and upserted.
The whole run is best-effort: one source failing (or being circuit-open) never
stops the others, and a run that pulls *something* is a success.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from ..config import settings
from ..store import Store
from .circuit import CircuitBreaker
from .client import FetchError, StealthClient
from .ratelimit import TokenBucket
from .sources import Source, build_sources

log = logging.getLogger("ingest.pipeline")


class Pipeline:
    def __init__(self, store: Store) -> None:
        self.store = store
        self.client = StealthClient()
        self.sources: list[Source] = build_sources(settings.enabled_sources)
        self.breakers: dict[str, CircuitBreaker] = {
            s.name: CircuitBreaker(settings.cb_fail_threshold, settings.cb_cooldown_seconds)
            for s in self.sources
        }
        self.buckets: dict[str, TokenBucket] = {
            s.name: TokenBucket(settings.rate_capacity, settings.rate_refill_per_sec)
            for s in self.sources
        }
        # Lightweight in-memory telemetry surfaced at /api/health.
        self.last_run: dict[str, Any] = {}
        self.source_stats: dict[str, dict[str, Any]] = {
            s.name: {"ok": 0, "fail": 0, "skipped_open": 0, "last_error": None,
                     "last_count": 0, "last_ok_ts": None}
            for s in self.sources
        }

    async def _run_source(self, source: Source) -> dict[str, Any]:
        breaker = self.breakers[source.name]
        stats = self.source_stats[source.name]
        if not breaker.allow():
            stats["skipped_open"] += 1
            log.info("skipping %s: circuit open", source.name)
            return {"source": source.name, "status": "circuit_open", "jobs": []}

        await self.buckets[source.name].acquire()
        try:
            jobs = await source.fetch(self.client)
            breaker.record_success()
            stats["ok"] += 1
            stats["last_count"] = len(jobs)
            stats["last_ok_ts"] = time.time()
            stats["last_error"] = None
            log.info("%s: fetched %d jobs", source.name, len(jobs))
            return {"source": source.name, "status": "ok", "jobs": jobs}
        except FetchError as exc:
            breaker.record_failure()
            stats["fail"] += 1
            stats["last_error"] = str(exc)
            log.warning("%s: fetch failed: %s", source.name, exc)
            return {"source": source.name, "status": "error", "jobs": [],
                    "error": str(exc)}
        except Exception as exc:  # noqa: BLE001 - a source bug must not kill the run
            breaker.record_failure()
            stats["fail"] += 1
            stats["last_error"] = f"unexpected: {exc}"
            log.exception("%s: unexpected error", source.name)
            return {"source": source.name, "status": "error", "jobs": [],
                    "error": str(exc)}

    async def run(self) -> dict[str, Any]:
        """One full sweep across all enabled sources."""
        started = time.time()
        # Sources are independent; run them concurrently but each self-paced.
        results = await asyncio.gather(*(self._run_source(s) for s in self.sources))

        # Dedup across sources within this run before persisting.
        seen: set[str] = set()
        deduped = []
        for r in results:
            for job in r["jobs"]:
                if job.id not in seen:
                    seen.add(job.id)
                    deduped.append(job)

        written = self.store.upsert_many(deduped) if deduped else {"new": 0, "updated": 0}
        summary = {
            "started_at": started,
            "duration_sec": round(time.time() - started, 2),
            "sources": [
                {k: v for k, v in r.items() if k != "jobs"} | {"count": len(r["jobs"])}
                for r in results
            ],
            "fetched": len(deduped),
            "written": written,
            "ok_sources": sum(1 for r in results if r["status"] == "ok"),
            "total_sources": len(results),
        }
        self.last_run = summary
        log.info("run complete: %s", summary["written"])
        return summary

    def health(self) -> dict[str, Any]:
        return {
            "breakers": {name: cb.snapshot() for name, cb in self.breakers.items()},
            "source_stats": self.source_stats,
            "last_run": self.last_run,
            "enabled_sources": [s.name for s in self.sources],
            "proxy_configured": bool(settings.proxy_url),
        }
