"""Unit tests for the resilience-critical bits: normalization, dedup, circuit,
rate limiter, and defensive parsing. No network — sources are exercised through
their _parse_one against representative and *broken* records.
"""
from __future__ import annotations

import asyncio
import time

from app.ingest.circuit import CircuitBreaker, State
from app.ingest.ratelimit import TokenBucket
from app.ingest.sources.arbeitnow import ArbeitnowSource
from app.ingest.sources.remotive import RemotiveSource
from app.models import Job, clean_text
from app.store import Store


def test_clean_text_strips_html_and_none():
    assert clean_text("<p>Hello   <b>world</b></p>") == "Hello world"
    assert clean_text(None) == ""
    assert clean_text(12345) == "12345"


def test_job_id_is_stable_and_dedups():
    a = Job.build(source="s", external_id="42", title="Dev", url="u")
    b = Job.build(source="s", external_id="42", title="Dev (updated)", url="u2")
    assert a.id == b.id  # same source+external_id => same identity


def test_job_requires_title():
    try:
        Job.build(source="s", external_id="1", title="   ")
        assert False, "expected ValueError"
    except ValueError:
        pass


def test_safe_parse_skips_broken_records():
    src = RemotiveSource()
    good = {"id": 1, "title": "Engineer", "company_name": "Acme", "url": "http://x"}
    broken = {"id": 2}  # no title -> must be skipped, not crash
    also_broken = None   # wrong type entirely
    jobs = src._safe_parse([good, broken, also_broken], src._parse_one)
    assert len(jobs) == 1
    assert jobs[0].title == "Engineer"


def test_arbeitnow_parse_handles_missing_fields():
    src = ArbeitnowSource()
    jobs = src._safe_parse(
        [{"slug": "x", "title": "Data Eng"}], src._parse_one  # minimal record
    )
    assert len(jobs) == 1 and jobs[0].company == ""


def test_store_upsert_dedup(tmp_path):
    store = Store(str(tmp_path / "t.db"))
    j = Job.build(source="s", external_id="1", title="Dev", url="u")
    assert store.upsert_many([j]) == {"new": 1, "updated": 0}
    assert store.upsert_many([j]) == {"new": 0, "updated": 1}
    assert store.count() == 1


def test_circuit_opens_and_recovers():
    cb = CircuitBreaker(fail_threshold=2, cooldown_seconds=0.05)
    assert cb.allow()
    cb.record_failure(); cb.record_failure()
    assert cb.state is State.OPEN and not cb.allow()
    time.sleep(0.06)
    assert cb.state is State.HALF_OPEN and cb.allow()  # probe permitted
    cb.record_success()
    assert cb.state is State.CLOSED


def test_token_bucket_paces():
    async def run():
        bucket = TokenBucket(capacity=2, refill_per_sec=10)
        start = time.monotonic()
        for _ in range(4):  # 2 free, then wait for refill
            await bucket.acquire()
        return time.monotonic() - start
    elapsed = asyncio.run(run())
    assert elapsed >= 0.1  # had to wait for at least 2 refills
