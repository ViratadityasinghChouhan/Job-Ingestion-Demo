"""Source adapter contract.

Each source owns exactly one job: turn its native payload into a list of `Job`.
Parsing is per-record and defensive — a single malformed entry is dropped and
counted, never allowed to abort the whole batch. That's the core of the
"markup changed overnight" resilience story.
"""
from __future__ import annotations

import logging
from abc import ABC, abstractmethod

from ...models import Job
from ..client import StealthClient

log = logging.getLogger("ingest.source")


class Source(ABC):
    #: stable slug used in config, storage, and the API
    name: str = "base"
    #: Accept header appropriate to this source's payload
    accept: str = "application/json"

    @abstractmethod
    async def fetch(self, client: StealthClient) -> list[Job]:
        """Pull and normalize. May raise FetchError to trip the circuit."""
        raise NotImplementedError

    def _safe_parse(self, records: list, parse_one) -> list[Job]:
        """Apply `parse_one` to each raw record, skipping (and counting) any that
        fail. One source changing a field name degrades to fewer rows, not zero."""
        jobs: list[Job] = []
        skipped = 0
        for rec in records:
            try:
                job = parse_one(rec)
                if job is not None:
                    jobs.append(job)
            except Exception as exc:  # noqa: BLE001 - defensive by design
                skipped += 1
                log.debug("%s: skipped a record: %s", self.name, exc)
        if skipped:
            log.warning("%s: skipped %d/%d malformed records",
                        self.name, skipped, len(records))
        return jobs
