"""Central configuration, read from environment with sane defaults.

Everything tunable about pacing, retries, and the circuit breaker lives here so
the ingestion behaviour can be changed at deploy time without touching code.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.environ[key])
    except (KeyError, ValueError):
        return default


def _env_int(key: str, default: int) -> int:
    try:
        return int(os.environ[key])
    except (KeyError, ValueError):
        return default


# Vercel sets VERCEL=1 in the runtime. On serverless there's no long-running
# process and only /tmp is writable, so we switch to serverless-safe defaults
# (ephemeral /tmp SQLite, no background scheduler, lazy ingest, tighter pacing to
# fit the function timeout). Explicit env vars still override everything below.
IS_SERVERLESS = os.environ.get("VERCEL") == "1"


def _default(serverless, normal):
    return serverless if IS_SERVERLESS else normal


@dataclass(frozen=True)
class Settings:
    # Storage (serverless: only /tmp is writable)
    db_path: str = os.environ.get("DB_PATH", _default("/tmp/jobs.db", "data/jobs.db"))

    # Scheduler: how often the background loop runs a full ingestion sweep.
    # Kept deliberately slow — we are a polite citizen of the sources we pull from.
    ingest_interval_seconds: int = _env_int("INGEST_INTERVAL_SECONDS", 900)  # 15 min
    ingest_interval_jitter: float = _env_float("INGEST_INTERVAL_JITTER", 0.25)
    ingest_on_startup: bool = os.environ.get(
        "INGEST_ON_STARTUP", _default("false", "true")).lower() == "true"

    # Serverless mode (e.g. Vercel): no long-running process, so the background
    # scheduler can't run. Instead we populate the store on first request
    # ("lazy ingest") and rely on an external cron to refresh.
    disable_scheduler: bool = os.environ.get(
        "DISABLE_SCHEDULER", _default("true", "false")).lower() == "true"
    lazy_ingest: bool = os.environ.get(
        "LAZY_INGEST", _default("true", "false")).lower() == "true"

    # Per-request pacing (applied inside a single source's fetch). Tighter on
    # serverless so a lazy-ingest sweep fits comfortably in the function timeout.
    request_min_delay: float = _env_float("REQUEST_MIN_DELAY", _default(0.15, 0.8))
    request_max_delay: float = _env_float("REQUEST_MAX_DELAY", _default(0.5, 2.5))

    # Token-bucket rate limit, per source.
    rate_capacity: int = _env_int("RATE_CAPACITY", 5)
    rate_refill_per_sec: float = _env_float("RATE_REFILL_PER_SEC", 0.5)

    # Retry / backoff.
    max_retries: int = _env_int("MAX_RETRIES", 4)
    backoff_base: float = _env_float("BACKOFF_BASE", 0.7)
    backoff_cap: float = _env_float("BACKOFF_CAP", 20.0)

    # Circuit breaker.
    cb_fail_threshold: int = _env_int("CB_FAIL_THRESHOLD", 4)
    cb_cooldown_seconds: float = _env_float("CB_COOLDOWN_SECONDS", 120.0)

    # HTTP.
    http_timeout: float = _env_float("HTTP_TIMEOUT", 20.0)
    # Optional upstream proxy (e.g. a rotating residential pool). Empty = direct.
    # This is the single hook that turns the design's rotation story on in prod.
    proxy_url: str = os.environ.get("PROXY_URL", "")

    # Which sources are enabled, in fallback priority order.
    enabled_sources: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            s.strip()
            for s in os.environ.get(
                "ENABLED_SOURCES", "remotive,arbeitnow,weworkremotely"
            ).split(",")
            if s.strip()
        )
    )


settings = Settings()
