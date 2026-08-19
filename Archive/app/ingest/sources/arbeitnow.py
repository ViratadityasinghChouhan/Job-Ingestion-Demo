"""Arbeitnow — https://www.arbeitnow.com/api/job-board-api

Free, public, paginated JSON job board API. Serves as the first fallback: a
different vendor, different schema, different failure modes, so a Remotive outage
doesn't take the pipeline down with it.
"""
from __future__ import annotations

from ...models import Job
from ..client import FetchError, StealthClient
from .base import Source

API = "https://www.arbeitnow.com/api/job-board-api"


class ArbeitnowSource(Source):
    name = "arbeitnow"
    accept = "application/json"

    async def fetch(self, client: StealthClient) -> list[Job]:
        resp = await client.get(API, accept=self.accept)
        if resp.status_code != 200:
            raise FetchError(f"arbeitnow returned {resp.status_code}")
        payload = resp.json()
        records = payload.get("data", []) if isinstance(payload, dict) else []
        return self._safe_parse(records, self._parse_one)

    def _parse_one(self, rec: dict) -> Job:
        return Job.build(
            source=self.name,
            external_id=str(rec.get("slug", "")),
            title=rec.get("title", ""),
            company=rec.get("company_name", ""),
            location=rec.get("location", ""),
            remote=bool(rec.get("remote")),
            url=rec.get("url", ""),
            category=(rec.get("job_types") or [""])[0] if rec.get("job_types") else "",
            tags=rec.get("tags") or [],
            description=rec.get("description", ""),
            posted_at=self._iso_from_epoch(rec.get("created_at")),
        )

    @staticmethod
    def _iso_from_epoch(value: object) -> str | None:
        try:
            from datetime import datetime, timezone
            return datetime.fromtimestamp(int(value), tz=timezone.utc).isoformat()
        except (TypeError, ValueError, OSError):
            return None
