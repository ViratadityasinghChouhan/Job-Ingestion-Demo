# 🛰️ Resilient Job-Listing Ingestion Demo

**🔴 Live demo: https://job-ingest.vercel.app** — open it and click “Run ingestion
now” (or just load it; it lazily ingests on first request).

A deployable service that pulls job listings from real sources **repeatedly,
without getting blocked** — demonstrated against **public, ToS-permitted**
job-board APIs/feeds, with the full anti-detection ingestion pattern built in.

- **Live sources (all permitted):** Remotive (JSON API), Arbeitnow (JSON API),
  We Work Remotely (RSS).
- **What it demonstrates end-to-end:** UA/header rotation & coherence, human-scale
  pacing + jitter, per-source rate limiting, retry with backoff, **circuit-breaker
  fail-over between sources**, defensive schema-drift-tolerant parsing, dedup, and
  full observability — nothing fails silently.

📄 See **[DESIGN.md](DESIGN.md)** (detection surface, ingestion strategy, resilience,
scope guardrail) and **[DECISIONS.md](DECISIONS.md)**.

---

## Run locally

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
# open http://localhost:8000  → click "Run ingestion now"
```

Or with Docker:

```bash
docker build -t job-ingest . && docker run -p 8000:8000 job-ingest
```

## Deploy

**Vercel (serverless — what the live demo runs on):**

```bash
vercel --prod   # uses vercel.json; app auto-detects serverless via $VERCEL
```

On Vercel the app runs statelessly: the background scheduler is off, SQLite lives
in `/tmp`, the store populates via **lazy ingest** on first request, and a daily
**Vercel Cron** hits `/api/ingest` to refresh. This is a deliberate adaptation —
the always-on scheduler + persistent volume design below is the better fit for a
long-running host.

**Host-agnostic Docker (full architecture — scheduler + persistence):**

The `Dockerfile` reads `$PORT`, so it drops onto any free host:

- **Render:** push repo → *New + → Blueprint* (uses `render.yaml`), or *New Web
  Service → Docker*. Health check path: `/api/health`.
- **Railway / Fly / any VPS:** build the image and run it; set env vars from
  `.env.example` as needed. Mount a volume at `/app/data` to persist SQLite.

## API

| Endpoint | Purpose |
|---|---|
| `GET /` | Dashboard UI (search, health, manual trigger) |
| `GET /api/jobs?q=&source=&remote=&limit=&offset=` | Query stored listings |
| `GET /api/health` | Circuit states, per-source stats, last-run summary, counts |
| `POST /api/ingest` | Trigger an on-demand ingestion sweep |

## Configuration

All optional — defaults are sane. See **[.env.example](.env.example)**. Key knobs:
`ENABLED_SOURCES` (which sources + fallback order), `INGEST_INTERVAL_SECONDS`,
pacing/backoff/circuit thresholds, and `PROXY_URL` (the production IP-rotation
hook).

## Tests

```bash
pip install pytest && python -m pytest -q
```

Covers normalization, stable-id dedup, defensive parsing against malformed
records, circuit-breaker open/half-open/recovery, and token-bucket pacing.

## Project layout

```
app/
  main.py              FastAPI app: routes + lifespan (starts scheduler)
  config.py            env-driven settings
  models.py            normalized Job + text cleaning + stable id
  store.py             SQLite upsert/dedup/query
  scheduler.py         jittered background ingestion loop
  ingest/
    client.py          stealth HTTP client (UA/header rotation, pacing, retry)
    ratelimit.py       async token bucket
    circuit.py         circuit breaker
    pipeline.py        orchestration + fail-over + telemetry
    sources/           per-source adapters (remotive, arbeitnow, weworkremotely)
  static/index.html    dashboard UI
tests/                 unit tests
```

> **Ethical scope.** This demo only ingests public, programmatically-intended
> endpoints, never authenticates, and never touches LinkedIn/Indeed/Naukri/
> Wellfound. The hostile-tier techniques for those sites are *documented* in
> DESIGN.md, not deployed. See DESIGN.md §4.
