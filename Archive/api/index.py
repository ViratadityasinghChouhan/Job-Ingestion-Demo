"""Vercel serverless entrypoint.

Vercel's Python runtime serves the module-level ASGI `app`. All routes are
rewritten to this function (see vercel.json), so FastAPI handles routing, the
UI, and the API exactly as it does locally — just without the always-on
scheduler (disabled via env) in favour of lazy ingest + a daily cron.
"""
from app.main import app  # noqa: F401  (re-exported for the Vercel runtime)
