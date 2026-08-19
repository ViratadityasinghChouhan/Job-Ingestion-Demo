"""SQLite-backed store with upsert dedup.

Deliberately tiny and synchronous — wrapped behind a lock and called from a
thread executor by the async layers. For a demo this is plenty; the schema and
access pattern port cleanly to Postgres if the volume ever justifies it.
"""
from __future__ import annotations

import os
import sqlite3
import threading
from typing import Any, Optional

from .models import Job

_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id          TEXT PRIMARY KEY,
    source      TEXT NOT NULL,
    external_id TEXT,
    title       TEXT NOT NULL,
    company     TEXT,
    location    TEXT,
    remote      INTEGER DEFAULT 0,
    url         TEXT,
    category    TEXT,
    tags        TEXT,
    description TEXT,
    posted_at   TEXT,
    ingested_at TEXT,
    first_seen  TEXT
);
CREATE INDEX IF NOT EXISTS idx_jobs_source ON jobs(source);
CREATE INDEX IF NOT EXISTS idx_jobs_ingested ON jobs(ingested_at DESC);
"""


class Store:
    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        directory = os.path.dirname(db_path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    def upsert_many(self, jobs: list[Job]) -> dict[str, int]:
        """Insert new jobs, refresh existing ones. Returns {new, updated}."""
        new = 0
        updated = 0
        with self._lock:
            cur = self._conn.cursor()
            for job in jobs:
                exists = cur.execute(
                    "SELECT 1 FROM jobs WHERE id = ?", (job.id,)
                ).fetchone()
                tags = ",".join(job.tags)
                if exists:
                    cur.execute(
                        """UPDATE jobs SET title=?, company=?, location=?, remote=?,
                           url=?, category=?, tags=?, description=?, posted_at=?,
                           ingested_at=? WHERE id=?""",
                        (job.title, job.company, job.location, int(job.remote),
                         job.url, job.category, tags, job.description, job.posted_at,
                         job.ingested_at, job.id),
                    )
                    updated += 1
                else:
                    cur.execute(
                        """INSERT INTO jobs (id, source, external_id, title, company,
                           location, remote, url, category, tags, description,
                           posted_at, ingested_at, first_seen)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (job.id, job.source, job.external_id, job.title, job.company,
                         job.location, int(job.remote), job.url, job.category, tags,
                         job.description, job.posted_at, job.ingested_at,
                         job.ingested_at),
                    )
                    new += 1
            self._conn.commit()
        return {"new": new, "updated": updated}

    def query(self, *, q: str = "", source: str = "", remote: Optional[bool] = None,
              limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if q:
            clauses.append("(title LIKE ? OR company LIKE ? OR description LIKE ?)")
            like = f"%{q}%"
            params += [like, like, like]
        if source:
            clauses.append("source = ?")
            params.append(source)
        if remote is not None:
            clauses.append("remote = ?")
            params.append(int(remote))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params += [max(1, min(limit, 500)), max(0, offset)]
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM jobs {where} ORDER BY ingested_at DESC LIMIT ? OFFSET ?",
                params,
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def count(self) -> int:
        with self._lock:
            return self._conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]

    def counts_by_source(self) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT source, COUNT(*) c FROM jobs GROUP BY source"
            ).fetchall()
        return {r["source"]: r["c"] for r in rows}

    @staticmethod
    def _row_to_dict(r: sqlite3.Row) -> dict[str, Any]:
        d = dict(r)
        d["remote"] = bool(d.get("remote"))
        d["tags"] = [t for t in (d.get("tags") or "").split(",") if t]
        return d
