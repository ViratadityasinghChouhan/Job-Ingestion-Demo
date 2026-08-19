# Design Document — Resilient Job-Listing Ingestion

> **Scope note up front.** The live demo pulls only from **public, ToS-permitted
> job-board APIs/feeds** (Remotive, Arbeitnow, We Work Remotely). The
> anti-detection design below is written for the *hostile* tier (LinkedIn,
> Indeed, Naukri, Wellfound) to answer the brief, but is **not** exercised
> against those sites. See §4 for exactly where we stop.

---

## System overview

```
                         ┌──────────────────────────────────────────────┐
                         │                FastAPI app                    │
                         │                                               │
   browser ──GET / ─────▶│  static dashboard (search, health, trigger)   │
                         │                                               │
                         │  /api/jobs   /api/health   POST /api/ingest    │
                         └───────┬───────────────────────┬──────────────┘
                                 │                        │
                     ┌───────────▼─────────┐    ┌─────────▼──────────┐
                     │   Scheduler (async) │    │    SQLite store    │
                     │  slow interval +    │    │  upsert + dedup by │
                     │  jitter, in-process │    │  stable content id │
                     └───────────┬─────────┘    └─────────▲──────────┘
                                 │                        │ normalized Job
                     ┌───────────▼──────────────────────────────────────┐
                     │                  Pipeline                         │
                     │  for each source (priority order), independently: │
                     │    ├─ TokenBucket (per-source rate limit)         │
                     │    ├─ CircuitBreaker (skip if open → fallback)    │
                     │    └─ StealthClient.get()                         │
                     │         ├─ rotate UA + coherent header set        │
                     │         ├─ pace (randomized human-scale delay)    │
                     │         ├─ retry: exp backoff + jitter, Retry-After│
                     │         └─ optional proxy (rotation hook)          │
                     └───────────┬──────────────────────────────────────┘
                                 │  raw payload
                     ┌───────────▼─────────┐
                     │  Source adapters    │  defensive per-record parse
                     │  remotive (JSON)    │  → one bad record is skipped,
                     │  arbeitnow (JSON)   │    never aborts the batch
                     │  weworkremotely(RSS)│
                     └─────────────────────┘
```

**Design principle running through all of it:** every failure mode degrades to
*fewer results*, never to a crash or a silent empty pipeline. A source can 429,
change its schema, or vanish, and the run still returns whatever the other
sources produced.

---

## 1. Detection surface — what gives an automated client away

| Signal | How a hostile site uses it | What this design does |
|---|---|---|
| **Default / library User-Agent** (`python-httpx/x.y`) | Instant block — no real user sends it | Rotate a pool of current, real desktop-browser UAs (`client.py:_USER_AGENTS`) |
| **Missing / thin headers** (no `Accept-Language`, no `Sec-Fetch-*`) | Real browsers always send a rich, ordered set | Emit a full header set; only include Chromium `sec-ch-ua` client hints when the UA *is* Chromium (`build_headers`) |
| **Incoherent headers** (Chrome UA + Firefox-shaped headers) | Cross-checking UA vs. header fingerprint is cheap and high-signal | Headers are generated *from* the chosen UA so the set stays internally consistent |
| **Request timing / bursts** | Scripts fire instantly and at fixed cadence; humans don't | Randomized per-request pacing (`_pace`), token-bucket smoothing, and **jittered** schedule intervals so the cadence isn't a metronome |
| **Retry storms** | Synchronized hammering after a failure is obvious and abusive | Exponential backoff **with full jitter**; honor `Retry-After` |
| **IP reputation / rate per IP** | Datacenter ASNs and per-IP volume are flagged | `PROXY_URL` hook routes through a rotating pool; per-source rate limiting caps volume |
| **TLS/JA3 & HTTP/2 fingerprint** | The TLS handshake of `httpx`/`requests` differs from a real Chrome | **Acknowledged, not solved** — belongs to the hostile tier (see §4 / Plan B) |
| **Headless-browser fingerprints** (`navigator.webdriver`, missing WebGL, etc.) | JS challenges probe the runtime | Out of scope: we don't run a browser for the low-risk sources because we don't need one |
| **CAPTCHA / behavioral challenges** | Triggered on suspicion | We back off and fall over to another source rather than try to solve them |

**What the demo actually closes:** the cheap, high-signal tells — UA, header
richness & coherence, timing, retry behavior, and (via the proxy hook) IP
rotation. Empirically these are what get a naive client blocked *first*. The
expensive tells (TLS fingerprint, headless JS challenges) are deliberately left
to Plan B because the permitted sources don't employ them.

---

## 2. Ingestion strategy — staying under the radar

- **Identity rotation.** Each request draws a fresh UA + coherent header set. In
  production the `PROXY_URL` hook points at a rotating residential/mobile proxy
  pool so IP and identity rotate together (rotating one without the other is
  itself a pattern).
- **Pacing.** Two layers: a randomized human-scale delay before every request,
  and a per-source token bucket that caps sustained rate. The scheduler interval
  is slow (default 15 min) and jittered ±25% so the *macro* cadence isn't
  fingerprintable either.
- **Session/identity management.** Sources are isolated: each has its own circuit
  breaker and rate bucket, so one source's trouble never bleeds into another. For
  cookie/session-based sites, session lifetime and rotation live behind the same
  per-source boundary.
- **Fallback when a source starts blocking mid-run.** This is the core of the
  design. Sources run in **priority order** behind circuit breakers. When the
  primary starts failing (429/5xx/network), its breaker trips **open** after N
  failures and the pipeline **skips it for a cooldown window**, leaning on the
  next source. The breaker then goes **half-open** to probe recovery with a
  single request. *This is demonstrated live:* in the first run Remotive failed
  (brotli decode) and Arbeitnow + We Work Remotely carried 274 listings with zero
  operator intervention.

### Plan B — when the primary approach is shut down in a week

Escalation ladder, cheapest first:

1. **Rotate identity harder.** Bigger UA pool, add the proxy pool, widen pacing.
   Covers most soft IP/volume blocks.
2. **Switch ingestion mode.** Prefer official/partner APIs and RSS over HTML
   scraping wherever they exist (why the demo's sources are API/RSS-first). A
   markup change can't break what was never HTML.
3. **Source substitution.** The adapter registry (`sources/__init__.py`) makes
   sources hot-swappable via the `ENABLED_SOURCES` env var — add/reorder/drop
   sources without code changes. If LinkedIn goes dark, an aggregator or a
   partner feed for the same roles slots in.
4. **Hostile-tier tooling** (only if authorized): a real browser engine
   (Playwright with stealth patches) to defeat JS/headless fingerprinting, and a
   TLS-fingerprint-matching client (e.g. `curl-impersonate`) for JA3. Expensive,
   brittle, and legally loaded — a last resort, gated on explicit sign-off.

---

## 3. Resilience — keeping the pipeline running instead of failing silently

| Failure | Mechanism | Where |
|---|---|---|
| Source **changes its markup/schema overnight** | Per-record defensive parsing: each record is parsed in isolation; failures are **skipped and counted**, not fatal. Everything downstream sees the normalized `Job` shape, so drift is contained to one adapter. | `sources/base.py:_safe_parse`, `models.py` |
| Source **rate-limits (429) or 5xx** | Retry with exp backoff + jitter, honor `Retry-After`; after N failures the circuit **opens** and traffic fails over to the next source. | `client.py`, `circuit.py` |
| **Empty / partial response** | An empty batch is a valid, logged outcome — the run continues and other sources still contribute; existing stored data is untouched. | `pipeline.py` |
| **Network / timeout** | Caught as `FetchError`, counted against the breaker, retried, then failed over. | `client.py` |
| A **source adapter has a bug** | Wrapped in a catch-all in the pipeline so one source's exception can't kill the sweep. | `pipeline.py:_run_source` |
| **Ingestion run crashes entirely** | The scheduler loop wraps each run and survives to the next interval. | `scheduler.py:_safe_run` |
| **Duplicate listings** across runs/sources | Stable content-hash id (`source + external_id/url`); store does upsert, so re-ingesting is idempotent (demonstrated: 2nd run = 0 new / 291 updated). | `models.py:make_id`, `store.py` |
| **Silent failure** (the worst kind) | Everything is observable: `/api/health` exposes circuit states, per-source ok/fail counts, last error, and last-run summary. Nothing fails quietly. | `pipeline.py:health`, UI |

**Anti-silent-failure stance:** the system never pretends success. A degraded
run reports *which* sources failed and *why*, both in logs and on the dashboard,
so "we're getting fewer LinkedIn rows" surfaces immediately instead of looking
like a slow week.

---

## 4. Where we stop — the scope guardrail

Every named platform's ToS prohibits scraping. The guardrail is concrete:

- **Only sources with a public API or feed intended for programmatic use** are
  enabled. The three demo sources qualify; LinkedIn/Indeed/Naukri/Wellfound do
  not and are **not** wired in.
- **No authenticated scraping.** We never log into an account, replay a session
  cookie, or act on behalf of a real user — the fastest way to get a *person*
  banned, not just an IP.
- **No CAPTCHA-solving, no anti-bot circumvention** against sites that actively
  challenge us. If a source challenges, we back off and fail over; we don't try
  to defeat the challenge.
- **Volume stays polite:** slow intervals, per-source rate caps, honoring
  `Retry-After`. We take what a feed offers, not everything we could extract.
- **The hostile-tier tooling in §2 Plan B is documented, not deployed.** It ships
  disabled and gated on explicit, written authorization for a specific engagement
  (e.g. a signed pentest scope or a platform's partner agreement).

The line: **public/permitted data at a courteous rate, no account impersonation,
no active anti-bot circumvention.** Everything past that line requires an
authorization document, not a config flag.
