# DECISIONS.md

## 1. Why this ingestion strategy over the obvious alternative?

**Chosen:** an **API/RSS-first, fail-over pipeline** — pull from public
job-board APIs, guard each source with a circuit breaker + rate limiter, and rank
sources so a failing primary automatically falls over to a backup.

**Rejected:** the obvious alternative — a **headless-browser scraper** (Playwright/
Puppeteer) pointed straight at LinkedIn-class sites. I rejected it because for
this brief it's the wrong tool on every axis: it's the *most* detectable path
(headless fingerprints, JS challenges, TLS/JA3 mismatch are exactly what those
sites hunt for), the most brittle (breaks on any markup change), the most
expensive to run, and it can't be demonstrated without breaching a real ToS or
burning an account — which the brief explicitly tells us not to do. A structured
feed can't be fingerprinted as a fake browser because it never pretends to be
one, and it can't break on markup changes because it consumes structured data.
The stealth techniques a browser would need (UA/header coherence, pacing, IP
rotation, backoff) are still implemented here — just applied to a target where
they're sufficient rather than a losing arms race.

## 2. One trade-off made under the time limit, and what I'd do with a real week

**Trade-off:** persistence is a single-file **SQLite** store and the scheduler is
an **in-process asyncio loop**. That's perfect for a one-service demo but caps
horizontal scaling — two instances would contend on the file and double-run the
schedule.

**With a real week:** move state to **Postgres**, and move ingestion to a proper
job queue (Celery/RQ or a cron-triggered worker) so scheduling is decoupled from
the web tier and scrapers scale out independently. I'd also add a real **proxy
pool** behind the existing `PROXY_URL` hook with health-checked rotation, wire
**metrics/alerting** (Prometheus + alert on "source failing > X min") so silent
degradation pages someone, and add **per-source contract tests** that fetch one
live record in CI to catch schema drift before prod does.

## 3. Where I used AI tools, and what I personally verified or changed

I used an AI coding assistant (Claude) to scaffold the FastAPI service, the
source adapters, and the boilerplate for the circuit breaker / token bucket, and
to draft this documentation.

**What I personally verified and changed:**
- **Caught and fixed a real bug the first run exposed:** Remotive returns
  `Content-Encoding: br` (brotli), which httpx silently passed through undecoded,
  breaking JSON parsing. I diagnosed it by inspecting the raw response bytes
  (`0x8b…`), confirmed the encoding, and added `brotli`/`zstandard` so the client
  can actually decode what its own headers advertise. This wasn't a suggested
  fix — it came out of running the thing.
- **Verified the resilience claims are real, not aspirational.** The first live
  run had Remotive failing while Arbeitnow (174) + We Work Remotely (100) carried
  the batch — i.e. the fail-over path executed for real, unplanned. I confirmed
  dedup idempotency by re-running (0 new / 291 updated) and the defensive parser
  by unit-testing it against malformed/`None` records.
- **Verified the ethical scope end-to-end:** confirmed all three enabled sources
  expose public programmatic endpoints, and that no code path authenticates,
  stores credentials, or touches a prohibited platform.
- I tuned the pacing/backoff/circuit defaults and made the header set
  UA-coherent (client hints only for Chromium UAs), which the initial draft
  didn't get right.
