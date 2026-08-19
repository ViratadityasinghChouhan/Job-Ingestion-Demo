"""We Work Remotely — https://weworkremotely.com/remote-jobs.rss

An RSS feed rather than JSON. Included on purpose: it exercises the *other* kind
of parsing resilience — feeds are HTML-in-XML, fields drift, and entries go
missing. `feedparser` is liberal in what it accepts, and `_safe_parse` drops any
entry we can't read. Serves as the second fallback in the chain.
"""
from __future__ import annotations

import feedparser

from ...models import Job
from ..client import FetchError, StealthClient
from .base import Source

FEED = "https://weworkremotely.com/remote-jobs.rss"


class WeWorkRemotelySource(Source):
    name = "weworkremotely"
    accept = "application/rss+xml, application/xml;q=0.9, */*;q=0.8"

    async def fetch(self, client: StealthClient) -> list[Job]:
        resp = await client.get(FEED, accept=self.accept)
        if resp.status_code != 200:
            raise FetchError(f"weworkremotely returned {resp.status_code}")
        parsed = feedparser.parse(resp.text)
        # feedparser sets bozo=1 on malformed feeds but still yields entries;
        # we tolerate that and let per-entry parsing decide what's usable.
        return self._safe_parse(list(parsed.entries), self._parse_one)

    def _parse_one(self, entry) -> Job:
        # WWR encodes "Company: Title" in the entry title; split defensively.
        raw_title = getattr(entry, "title", "") or ""
        company, _, title = raw_title.partition(":")
        if not title:
            title, company = company, ""
        region = ""
        for tag in getattr(entry, "tags", []) or []:
            term = getattr(tag, "term", "")
            if term:
                region = term
                break
        return Job.build(
            source=self.name,
            external_id=getattr(entry, "id", "") or getattr(entry, "link", ""),
            title=title.strip() or raw_title,
            company=company.strip(),
            location=region,
            remote=True,
            url=getattr(entry, "link", ""),
            category=region,
            description=getattr(entry, "summary", ""),
            posted_at=getattr(entry, "published", None),
        )
