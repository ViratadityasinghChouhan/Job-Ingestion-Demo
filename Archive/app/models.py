"""Normalized data model.

Every source, however messy its native payload, is mapped onto `Job`. Downstream
code (storage, API, UI) only ever sees this shape — so a source changing its
markup is contained to one adapter, never leaks past this boundary.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Optional

from pydantic import BaseModel, Field

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def clean_text(value: object, limit: int = 4000) -> str:
    """Strip HTML tags and collapse whitespace. Tolerant of None / non-str."""
    if value is None:
        return ""
    text = _TAG_RE.sub(" ", str(value))
    text = _WS_RE.sub(" ", text).strip()
    return text[:limit]


class Job(BaseModel):
    id: str = Field(..., description="Stable dedup key: sha1 of source + external id/url")
    source: str
    external_id: str = ""
    title: str
    company: str = ""
    location: str = ""
    remote: bool = False
    url: str = ""
    category: str = ""
    tags: list[str] = Field(default_factory=list)
    description: str = ""
    posted_at: Optional[str] = None  # ISO-8601 string, source's stated post time
    ingested_at: str = ""

    @staticmethod
    def make_id(source: str, external_id: str, url: str, title: str) -> str:
        basis = external_id or url or title
        raw = f"{source}::{basis}".encode("utf-8", "ignore")
        return hashlib.sha1(raw).hexdigest()

    @classmethod
    def build(cls, *, source: str, external_id: str = "", title: str, url: str = "",
              company: str = "", location: str = "", remote: bool = False,
              category: str = "", tags: Optional[list[str]] = None,
              description: str = "", posted_at: Optional[str] = None) -> "Job":
        title = clean_text(title, 300)
        if not title:
            raise ValueError("job has no title after normalization")
        return cls(
            id=cls.make_id(source, external_id, url, title),
            source=source,
            external_id=str(external_id or ""),
            title=title,
            company=clean_text(company, 200),
            location=clean_text(location, 200),
            remote=bool(remote),
            url=clean_text(url, 1000),
            category=clean_text(category, 120),
            tags=[clean_text(t, 60) for t in (tags or []) if clean_text(t, 60)][:15],
            description=clean_text(description, 4000),
            posted_at=posted_at,
            ingested_at=datetime.now(timezone.utc).isoformat(),
        )
