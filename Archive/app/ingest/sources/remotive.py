"""Remotive — https://remotive.com/api/remote-jobs

A free, public, documented JSON API for remote jobs. Remotive explicitly offers
this endpoint for programmatic use, which is why it's the *primary* source: the
demo stays firmly inside ToS while still exercising the full ingestion path.
"""
from __future__ import annotations

from ...models import Job
from ..client import FetchError, StealthClient
from .base import Source

API = "https://remotive.com/api/remote-jobs"


class RemotiveSource(Source):
    name = "remotive"
    accept = "application/json"

    async def fetch(self, client: StealthClient) -> list[Job]:
        resp = await client.get(API, accept=self.accept, params={"limit": 50})
        if resp.status_code != 200:
            raise FetchError(f"remotive returned {resp.status_code}")
        payload = resp.json()
        records = payload.get("jobs", []) if isinstance(payload, dict) else []
        return self._safe_parse(records, self._parse_one)

    def _parse_one(self, rec: dict) -> Job:
        return Job.build(
            source=self.name,
            external_id=str(rec.get("id", "")),
            title=rec.get("title", ""),
            company=rec.get("company_name", ""),
            location=rec.get("candidate_required_location", ""),
            remote=True,
            url=rec.get("url", ""),
            category=rec.get("category", ""),
            tags=rec.get("tags") or [],
            description=rec.get("description", ""),
            posted_at=rec.get("publication_date"),
        )
