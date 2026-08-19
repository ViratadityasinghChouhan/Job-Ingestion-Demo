"""FastAPI application: API + static UI + background ingestion.

Endpoints:
  GET  /               -> the dashboard UI
  GET  /api/jobs       -> query stored listings (q, source, remote, limit, offset)
  GET  /api/health     -> circuit states, per-source stats, last run, store counts
  POST /api/ingest     -> trigger an on-demand sweep (useful for the live demo)

State (store, pipeline) is created lazily via module-level singletons rather than
only in the ASGI lifespan, so the app also works on serverless hosts (e.g.
Vercel) that don't reliably run lifespan events. The background scheduler is
skipped in that mode (`DISABLE_SCHEDULER`); freshness comes from lazy ingest +
an external cron instead.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .ingest.pipeline import Pipeline
from .scheduler import Scheduler
from .store import Store

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("app")

STATIC_DIR = Path(__file__).parent / "static"

# Lazily-initialized singletons — safe under serverless cold starts.
_singletons: dict[str, object] = {}
_lazy_lock = asyncio.Lock()


def get_store() -> Store:
    if "store" not in _singletons:
        _singletons["store"] = Store(settings.db_path)
    return _singletons["store"]  # type: ignore[return-value]


def get_pipeline() -> Pipeline:
    if "pipeline" not in _singletons:
        _singletons["pipeline"] = Pipeline(get_store())
    return _singletons["pipeline"]  # type: ignore[return-value]


async def _maybe_lazy_ingest() -> None:
    """On serverless, the store starts empty each cold start. If lazy ingest is
    enabled and nothing is stored yet, run one sweep (guarded so concurrent
    requests don't all trigger it)."""
    if not settings.lazy_ingest:
        return
    if get_store().count() > 0:
        return
    async with _lazy_lock:
        if get_store().count() == 0:
            log.info("lazy ingest: store empty, running one sweep")
            await get_pipeline().run()


@asynccontextmanager
async def lifespan(app: FastAPI):
    get_store()
    pipeline = get_pipeline()
    scheduler: Optional[Scheduler] = None
    if not settings.disable_scheduler:
        scheduler = Scheduler(pipeline)
        scheduler.start()
        log.info("started with scheduler; sources=%s", settings.enabled_sources)
    else:
        log.info("started (scheduler disabled / serverless); sources=%s",
                 settings.enabled_sources)
    try:
        yield
    finally:
        if scheduler:
            await scheduler.stop()


app = FastAPI(title="Job Ingestion Demo", version="1.0.0", lifespan=lifespan)


@app.get("/api/jobs")
async def api_jobs(
    q: str = Query("", max_length=200),
    source: str = Query("", max_length=60),
    remote: Optional[bool] = Query(None),
    limit: int = Query(60, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    await _maybe_lazy_ingest()
    store = get_store()
    jobs = store.query(q=q, source=source, remote=remote, limit=limit, offset=offset)
    return {"count": len(jobs), "total": store.count(), "jobs": jobs}


@app.get("/api/health")
async def api_health():
    store = get_store()
    pipeline = get_pipeline()
    return {
        "status": "ok",
        "stored_total": store.count(),
        "by_source": store.counts_by_source(),
        **pipeline.health(),
    }


@app.post("/api/ingest")
async def api_ingest():
    summary = await get_pipeline().run()
    return JSONResponse(summary)


@app.get("/")
async def index():
    return FileResponse(STATIC_DIR / "index.html")


# Serve any other static assets (kept minimal — the UI is a single file).
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
