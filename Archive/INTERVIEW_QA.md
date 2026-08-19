# Interview Q&A — Job-Listing Ingestion Project

Prep for questions an interviewer is likely to ask about this project. Answers
are grounded in what was actually built and the real problems hit during the
build. Where a question is a trap, the trap is called out.

---

## A. Project framing & the big picture

**Q1. Give me the 30-second overview.**
It's a service that pulls job listings from real sources repeatedly without
getting blocked. The demo runs against three *public, ToS-permitted* job-board
feeds (Remotive, Arbeitnow, We Work Remotely), but the design is built for the
hostile case (LinkedIn/Indeed/Naukri). Each source runs behind a rate limiter and
a circuit breaker, requests carry rotated, coherent browser headers with
human-scale pacing, parsing is defensive so a schema change degrades to fewer rows
instead of a crash, and everything is observable so nothing fails silently. It's
deployed live on Vercel and also ships as a host-agnostic Docker image.

**Q2. Why did you pick those three sources?**
Two reasons. First, ethics/legality: all three expose endpoints *intended* for
programmatic use, so the demo stays inside ToS instead of me getting an account
banned to impress you. Second, engineering diversity: two are JSON APIs with
different schemas and one is an RSS feed, so the pipeline exercises two genuinely
different parsing/failure modes and a real fallback chain across vendors.

**Q3. The brief was about *evading detection*. Isn't running against friendly
APIs dodging the hard part?**
The hard part is the *design*, and it's all here — UA/header rotation & coherence,
pacing, backoff, IP-rotation hook, circuit-breaker fail-over. What I deliberately
didn't do is *exercise* that against a site whose ToS forbids it, because the
brief explicitly said not to get an account banned or breach a real ToS. So the
evasion techniques are implemented and demonstrated against a permitted target;
only the last, legally-loaded tier (defeating CAPTCHAs / TLS fingerprinting on a
hostile site) is documented rather than run. That's a scope decision, not a gap.

---

## B. Detection surface (anti-bot)

**Q4. What actually gives an automated client away?**
Cheapest-to-detect first: the default library User-Agent (`python-httpx/x`),
missing headers (no `Accept-Language`, no `Sec-Fetch-*`), and *incoherent* headers
(a Chrome UA sending Firefox-shaped headers). Then behavioral: fixed timing,
instantaneous bursts, retry storms after a failure. Then infra: datacenter IP
reputation and per-IP volume. Then the expensive tier: TLS/JA3 handshake
fingerprints (httpx's handshake ≠ real Chrome's) and headless-browser JS
fingerprints (`navigator.webdriver`, missing WebGL, etc.).

**Q5. Which of those does your design close, and which not?**
Closes: UA rotation, rich *and coherent* header sets (client-hints only emitted
for Chromium UAs), randomized per-request pacing, token-bucket rate smoothing,
jittered schedule interval, exponential backoff with full jitter, and an IP
rotation hook via `PROXY_URL`. Does **not** close: TLS/JA3 fingerprinting and
headless JS challenges — those need `curl-impersonate` and a stealth-patched real
browser, which belong to the hostile tier and are out of scope for the low-risk
demo. I'd rather be honest about that boundary than claim I beat CAPTCHAs.

**Q6. Why do you emit `sec-ch-ua` only for Chrome UAs?**
Coherence. Client Hints are a Chromium feature. A request advertising a Firefox
User-Agent but sending `sec-ch-ua` is instantly incoherent — that mismatch is
higher signal than just having an odd UA. The header set is generated *from* the
chosen UA so the whole fingerprint stays internally consistent.

**Q7. What's "full jitter" and why not just exponential backoff?**
Plain exponential backoff makes many clients retry at the *same* moments after a
shared failure (a synchronized thundering herd), which is both abusive and an
obvious pattern. Full jitter picks a random delay in `[0, exp_backoff]`, spreading
retries out. It's the AWS-recommended variant. I also honor `Retry-After` when the
server sends it, because ignoring an explicit "come back in N seconds" is the
rudest possible signal.

---

## C. Ingestion strategy

**Q8. Walk me through the fallback chain.**
Sources are ordered by priority. Each has its own circuit breaker. On a run, every
source is attempted (concurrently, but each self-paced). If a source throws —
429, 5xx, network error — its breaker records a failure; after N failures the
breaker trips **open** and that source is skipped entirely for a cooldown window,
so we stop hammering something that's already angry and lean on the others. After
cooldown it goes **half-open** and gets one probe request; success closes it,
failure re-opens it. The run succeeds as long as *any* source produced data.

**Q9. Did the fallback actually work, or is that theoretical?**
It fired for real, unplanned, on the very first run. Remotive failed (the brotli
bug — see Q22) while Arbeitnow and We Work Remotely carried 274 listings with zero
intervention. That's the fallback path executing in anger, which is the best
possible evidence it works.

**Q10. How do you manage identity/sessions?**
Per-request: a fresh UA + coherent header set. Per-source: isolated circuit
breaker and token bucket, so one source's trouble never bleeds into another. In
production the `PROXY_URL` hook routes through a rotating residential/mobile pool
so IP and identity rotate *together* — rotating one but not the other is itself a
detectable pattern (same IP, ten different browsers). For cookie/session sites,
session lifetime and rotation live behind that same per-source boundary.

**Q11. What's your Plan B when the primary gets shut down in a week?**
An escalation ladder, cheapest first: (1) rotate harder — bigger UA pool, turn on
the proxy pool, widen pacing; (2) switch *mode* — prefer official API/RSS over
HTML scraping wherever it exists (a markup change can't break what was never
HTML); (3) substitute sources — the adapter registry makes sources hot-swappable
via one env var, so a dead source is swapped for an aggregator or partner feed
without code changes; (4) only if authorized, the hostile-tier tooling (real
browser + TLS impersonation). Each rung is more expensive and more brittle, so I
climb only as far as I have to.

**Q12. Why concurrent source fetches instead of sequential?**
The sources are independent, so `asyncio.gather` runs them in parallel and the
run's wall-clock is the *slowest single source*, not the sum. Each source is still
internally paced and rate-limited, so concurrency across sources doesn't translate
into a burst against any one of them. If I were hitting one source many times I'd
pipeline within it, not fan out.

---

## D. Resilience

**Q13. The source changes its markup overnight. What happens?**
Parsing is per-record and defensive (`_safe_parse`). Each record is parsed in
isolation inside a try/except; a record that fails is skipped and *counted*, not
fatal. So a renamed field drops some rows and logs a warning spike — it doesn't
crash the batch or the service. And because every source maps onto one normalized
`Job` shape, the blast radius of any markup change is exactly one adapter;
storage, API, and UI never see the raw payload.

**Q14. A response comes back empty. How do you not silently break?**
An empty batch is a valid, logged outcome — the run continues, other sources still
contribute, and existing stored data is untouched (we never wipe-then-write).
"Silent" is the specific failure I designed against: `/api/health` exposes each
source's ok/fail counts, last error, last row count, and the circuit state, so
"we're getting fewer rows from source X" is visible immediately instead of looking
like a slow week. A degraded run *reports* that it's degraded.

**Q15. How do you avoid duplicates across runs and across sources?**
Every job gets a stable content-hash ID: `sha1(source + external_id | url |
title)`. The store does an upsert on that ID, so re-ingesting is idempotent —
re-running a full sweep produced 0 new / 291 updated, which I verified. Within a
single run I also dedup by ID before writing, so the same posting appearing in two
sources doesn't double-insert.

**Q16. What layers of failure handling are there, top to bottom?**
Request: retry with backoff + `Retry-After`. Source: circuit breaker + fail-over.
Record: defensive per-record parse. Run: the pipeline wraps each source in a
catch-all so one source's bug can't kill the sweep. Scheduler: the loop wraps each
run so a crashed run just retries next interval instead of killing the background
task. Five independent layers, each containing failure at its own level.

---

## E. Architecture & code choices

**Q17. Why FastAPI + SQLite instead of something heavier?**
It's a demo that needs to be *run and understood* quickly, so I optimized for
minimal moving parts: one service, one file for storage, no broker, no external
DB. FastAPI gives async I/O (which matters — this is I/O-bound HTTP work) and free
API docs. SQLite is a single file with real SQL and indexes. Both port cleanly
upward: the store's access pattern is plain SQL that moves to Postgres, and the
async pipeline moves behind a queue. I picked the smallest thing that doesn't
box me in.

**Q18. Why a token bucket for rate limiting instead of a fixed sleep?**
A fixed sleep caps rate but wastes time when you're under budget and can't absorb
a legitimate small burst. A token bucket lets a few requests through immediately
(up to capacity) then throttles to the refill rate — it smooths sustained rate
while still allowing human-like short bursts. It's also the standard, well-understood
primitive, so it's easy to reason about and tune with two numbers.

**Q19. Explain your circuit breaker states.**
Closed = normal, requests flow, failures counted. After N consecutive-ish failures
it trips **Open** = short-circuit, skip the source for a cooldown, don't even try.
After cooldown → **Half-Open** = allow exactly one probe; if it succeeds, close and
reset; if it fails, re-open for another cooldown. The point is to stop wasting
requests (and looking abusive) against a source that's down, while still
automatically detecting recovery without human intervention.

**Q20. Why normalize everything to one `Job` model? Isn't that lossy?**
It's a deliberate boundary. Downstream code should never care which source a row
came from or how messy its native payload was. Normalizing at the adapter edge
means schema drift, weird encodings, and vendor quirks are contained to one file
each. It can be lossy, but the normalized fields are the ones the product needs;
if I needed source-specific fields later I'd add a JSON "raw" column rather than
leak the raw shape everywhere.

**Q21. How is the code organized and why?**
By responsibility: `client` (stealth HTTP), `ratelimit`, `circuit`, `sources/*`
(one adapter per source behind a common ABC), `pipeline` (orchestration +
fail-over + telemetry), `store` (persistence/dedup), `scheduler` (background
loop), `main` (API + UI). The ABC + registry means adding a source is one new file
plus one line — the open/closed principle in practice. Each anti-detection concern
is its own small, testable unit.

---

## F. The war stories (best answers you have)

**Q22. Tell me about a bug you hit and how you found it.**
On the first live run Remotive failed with `'utf-8' codec can't decode byte 0x8b`.
`0x8b` is part of the gzip/compressed magic bytes, so I suspected a compression
issue, inspected the raw response, and saw `Content-Encoding: br` — Remotive serves
**Brotli**. httpx only decodes Brotli if the `brotli` package is installed; it
wasn't, so it handed back compressed bytes and JSON parsing choked. The subtlety:
my own "realistic headers" advertised `Accept-Encoding: ...br`, so I was *asking*
for Brotli while unable to decode it. Fix was adding `brotli` + `zstandard`. Good
lesson: if you advertise an encoding, you'd better be able to decode it — and the
fallback chain masked the failure so well I had to read the per-source telemetry
to even notice.

**Q23. Tell me about a deployment problem.**
The first Vercel deploy 404'd on every route — but the 404 body was FastAPI's own
`{"detail":"Not Found"}`, which told me the app was *running* and the routing was
wrong, not the build. Vercel recently changed rewrite semantics for backend
frameworks: an internal rewrite now passes the *destination* path (`/api/index`)
to the app instead of the original path, so no FastAPI route matched. I switched
from `rewrites` to legacy `routes` (which preserves the original request path) and
made the app auto-detect serverless via Vercel's `$VERCEL` env var so it flips to
`/tmp` storage, no scheduler, and lazy ingest without any manual env plumbing.
Reading the error *body*, not just the status code, is what pointed straight at
routing.

---

## G. Deployment & serverless

**Q24. Vercel is serverless — how does a long-running scraper even work there?**
It doesn't, natively, so I adapted rather than pretended. On Vercel there's no
always-on process and only `/tmp` is writable, so: the background scheduler is
disabled, SQLite lives in `/tmp`, the store populates via **lazy ingest** (first
request triggers one sweep, guarded by a lock so concurrent requests don't all
fire it), and a daily **Vercel Cron** hits `/api/ingest` to refresh. The app
detects Vercel automatically and switches modes. The full scheduler + persistent
volume design still ships for the Docker/VPS path, which is the better fit.

**Q25. What are the downsides of that serverless version?**
Cold starts re-ingest (the `/tmp` DB doesn't persist across instances), so first
request after a cold start is slower and data isn't durable. Cron on the free tier
is once-daily. It's a demo-grade trade-off — fine to *show the pattern working at
a URL*, wrong for production. For real durability I'd point the store at Postgres
or Vercel KV, or just run the Docker image on an always-on host.

**Q26. Why ship both a Vercel and a Docker path?**
Different jobs. Vercel gave me a free, already-authenticated public URL to prove
it works live. Docker preserves the real architecture (scheduler + persistence)
and is host-agnostic — it runs identically on Render, Railway, Fly, or a VPS. The
`$PORT`-aware Dockerfile means "deploy anywhere" isn't a slogan.

---

## H. Scaling & production hardening

**Q27. This works for 3 sources. How does it scale to 50?**
The per-source isolation (breaker + bucket + adapter) already scales
horizontally in *config*. The bottlenecks are the single SQLite file and the
in-process scheduler — two instances would contend on the file and double-run the
schedule. Production version: Postgres for state, a real job queue (Celery/RQ or
cron-triggered workers) so scheduling is decoupled from the web tier and scrapers
scale out independently, and a shared proxy pool with health-checked rotation.

**Q28. How would you monitor this in production?**
Export the telemetry I already collect (per-source ok/fail, circuit state, rows
per run) as Prometheus metrics, and alert on the things that matter: "source X
failing > N minutes", "circuit open", "run wrote 0 rows", "skip rate on parsing
> threshold" (that last one is the early-warning for a schema change). The
guiding principle is the same as the code's: make degradation loud.

**Q29. How do you catch a schema change *before* production does?**
Per-source contract tests in CI that fetch one live record and assert the fields
the adapter depends on still exist. It's a canary — cheap, and it turns "markup
changed overnight and we noticed from the alert spike" into "CI went red before we
shipped."

**Q30. Where's the state? What happens on restart?**
SQLite on disk (or `/tmp` on serverless). On a normal host the data survives
restart because it's on a mounted volume; the scheduler just resumes its loop. On
serverless it's ephemeral by design, backfilled by lazy ingest. Nothing about a
restart corrupts state because writes are idempotent upserts.

---

## I. Ethics, legal, scope

**Q31. Every one of these platforms bans scraping. Where do you draw the line?**
Concretely: only sources with a public/programmatic endpoint are enabled; no
authenticated scraping (never log into or impersonate a real account — that's how
you get a *person* banned, not just an IP); no CAPTCHA-solving or active anti-bot
circumvention against sites that challenge us (we back off and fail over instead);
polite volume (slow intervals, rate caps, honor `Retry-After`). The line: public/
permitted data at a courteous rate, no impersonation, no active circumvention.
Crossing it requires an authorization *document* — a signed pentest scope or a
partner agreement — not a config flag.

**Q32. Isn't rotating User-Agents inherently deceptive / bad faith?**
There's a spectrum. Sending a realistic UA and pacing politely is closer to "being
a well-behaved client" than "forging identity to breach access controls." The
ethical weight comes from *what you're accessing* and *whether you're
circumventing an access-control or an explicit prohibition*. On a public feed
that's fine; on an authenticated, ToS-forbidden site it isn't, which is exactly
why the demo runs on the former. The techniques are dual-use; the target and the
authorization determine whether use is legitimate.

**Q33. If a source sends a CAPTCHA, what do you do?**
Back off and fail over — treat it as a hard "no" from that source for the cooldown
window. I don't try to solve it. Solving challenges is both an arms race and a
clear signal the operator doesn't want automated access, which is past my
guardrail without explicit authorization.

---

## J. Trade-offs, reflection, AI usage

**Q34. What's the biggest trade-off you made under the time limit?**
Single-file SQLite + in-process asyncio scheduler. Perfect for a one-service demo,
but it caps horizontal scaling. With a real week: Postgres, a proper job queue,
a health-checked proxy pool, Prometheus alerting, and per-source contract tests.
I chose the smallest thing that demonstrates the pattern honestly and ports
upward, over building infrastructure the demo doesn't need.

**Q35. Where did you use AI, and what did you actually own?**
I used an AI assistant to scaffold the FastAPI service, the adapters, and the
breaker/bucket boilerplate, and to draft docs. What I owned: diagnosing and fixing
the Brotli bug (that came from running it, not from a suggestion), fixing the
Vercel routing by reading the error body and switching to legacy `routes`, tuning
the pacing/backoff/circuit defaults, making the header set UA-coherent, and
*verifying the resilience claims are real* — the unplanned fail-over, the
idempotent re-run, the defensive parser against malformed records. I treated
generated code as a draft to verify, not an answer to trust.

**Q36. If you had one more week, what's the first thing you'd build?**
The proxy pool + IP rotation behind the existing `PROXY_URL` hook, because that's
the single highest-leverage thing for the *actual* brief (surviving on a hostile
source), and everything else (Postgres, queue, alerting) is standard scaling I
know how to do. I'd pair it with the CI contract tests so I find schema drift
before it finds me.

**Q37. What would you do differently if you started over?**
I'd wire the observability (structured metrics + a couple of alerts) in from the
first commit instead of relying on the `/api/health` snapshot, because the Brotli
failure was invisible until I read per-source stats — that near-miss is exactly
the argument for making degradation loud by default.

---

## K. Rapid-fire / gotcha

- **Why async, not threads?** The work is I/O-bound HTTP; async gives high
  concurrency without thread overhead, and httpx is async-native.
- **Is SQLite safe under async?** I wrap it in a lock and keep writes short; it's
  called from the event loop but access is serialized. For real concurrency →
  Postgres.
- **What if two lazy-ingest requests race?** An `asyncio.Lock` + double-check on
  `count()==0` ensures only one sweep runs; the second waits and sees populated
  data.
- **Why hash `external_id | url | title` in that order?** Prefer the source's
  stable ID; fall back to URL, then title, so we still get a usable identity even
  when a source omits IDs.
- **What does `bozo` mean in the RSS source?** feedparser sets `bozo=1` on a
  malformed feed but still yields entries; I tolerate it and let per-entry parsing
  decide what's usable rather than reject the whole feed.
- **Why `follow_redirects=True`?** Job boards commonly 301 to canonical URLs;
  not following them would drop valid responses.
- **Biggest risk in prod?** IP-level blocking — which is why the proxy hook exists
  and why volume is kept polite.
