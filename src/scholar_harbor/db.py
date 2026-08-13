from __future__ import annotations

import json
import sqlite3
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
    id TEXT PRIMARY KEY,
    query TEXT NOT NULL,
    intent_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS papers (
    search_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    doi TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    data_json TEXT NOT NULL,
    selected INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (search_id, paper_id),
    FOREIGN KEY (search_id) REFERENCES searches(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS download_jobs (
    id TEXT PRIMARY KEY,
    search_id TEXT NOT NULL,
    status TEXT NOT NULL,
    total INTEGER NOT NULL,
    completed INTEGER NOT NULL DEFAULT 0,
    failed INTEGER NOT NULL DEFAULT 0,
    message TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS download_items (
    job_id TEXT NOT NULL,
    paper_id TEXT NOT NULL,
    status TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    file_path TEXT NOT NULL DEFAULT '',
    zotero_key TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (job_id, paper_id),
    FOREIGN KEY (job_id) REFERENCES download_jobs(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_papers_search_score ON papers(search_id, paper_id);
CREATE INDEX IF NOT EXISTS idx_download_items_job_status ON download_items(job_id, status);
"""


class Database:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.RLock()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self.connect() as conn:
            conn.executescript(SCHEMA)
            conn.execute("PRAGMA optimize")

    def recover_interrupted_jobs(self) -> None:
        """Turn in-memory work interrupted by an app restart into retryable items."""
        now = datetime.now(UTC).isoformat()
        with self._lock, self.connect() as conn:
            conn.execute(
                """
                UPDATE download_items
                SET status='needs_login', message=?
                WHERE status IN ('queued', 'checking_zotero', 'browser_login')
                """,
                ("应用曾在下载期间重启；请点击重试继续，已完成的浏览器认证会保留。",),
            )
            job_ids = [row["id"] for row in conn.execute("SELECT id FROM download_jobs WHERE status IN ('queued', 'running')")]
            for job_id in job_ids:
                counts = conn.execute(
                    "SELECT COUNT(*) total, SUM(status='complete') completed, SUM(status='failed') failed, SUM(status='needs_login') needs_login FROM download_items WHERE job_id=?",
                    (job_id,),
                ).fetchone()
                conn.execute(
                    "UPDATE download_jobs SET status='complete', completed=?, failed=?, updated_at=? WHERE id=?",
                    (counts["completed"] or 0, (counts["failed"] or 0) + (counts["needs_login"] or 0), now, job_id),
                )

    def save_search(self, search_id: str, query: str, intent: dict[str, Any], papers: list[dict[str, Any]]) -> None:
        now = datetime.now(UTC).isoformat()
        with self._lock, self.connect() as conn:
            conn.execute(
                "INSERT INTO searches(id, query, intent_json, created_at) VALUES (?, ?, ?, ?)",
                (search_id, query, json.dumps(intent, ensure_ascii=False), now),
            )
            conn.executemany(
                "INSERT INTO papers(search_id, paper_id, doi, title, data_json) VALUES (?, ?, ?, ?, ?)",
                [
                    (
                        search_id,
                        p["id"],
                        p.get("doi", ""),
                        p["title"],
                        json.dumps(p, ensure_ascii=False),
                    )
                    for p in papers
                ],
            )

    def get_papers(self, search_id: str, paper_ids: list[str]) -> list[dict[str, Any]]:
        placeholders = ",".join("?" for _ in paper_ids)
        with self._lock, self.connect() as conn:
            rows = conn.execute(
                f"SELECT data_json FROM papers WHERE search_id = ? AND paper_id IN ({placeholders})",
                [search_id, *paper_ids],
            ).fetchall()
        return [json.loads(row["data_json"]) for row in rows]

    def create_job(self, job_id: str, search_id: str, paper_ids: list[str]) -> None:
        now = datetime.now(UTC).isoformat()
        with self._lock, self.connect() as conn:
            conn.execute(
                "INSERT INTO download_jobs(id, search_id, status, total, created_at, updated_at) VALUES (?, ?, 'queued', ?, ?, ?)",
                (job_id, search_id, len(paper_ids), now, now),
            )
            conn.executemany(
                "INSERT INTO download_items(job_id, paper_id, status) VALUES (?, ?, 'queued')",
                [(job_id, paper_id) for paper_id in paper_ids],
            )

    def update_job_item(self, job_id: str, paper_id: str, status: str, message: str = "", file_path: str = "", zotero_key: str = "") -> None:
        now = datetime.now(UTC).isoformat()
        with self._lock, self.connect() as conn:
            conn.execute(
                "UPDATE download_items SET status=?, message=?, file_path=?, zotero_key=? WHERE job_id=? AND paper_id=?",
                (status, message, file_path, zotero_key, job_id, paper_id),
            )
            counts = conn.execute(
                "SELECT COUNT(*) total, SUM(status='complete') completed, SUM(status='failed') failed, SUM(status='needs_login') needs_login FROM download_items WHERE job_id=?",
                (job_id,),
            ).fetchone()
            done = (counts["completed"] or 0) + (counts["failed"] or 0) + (counts["needs_login"] or 0)
            job_status = "complete" if done == counts["total"] else "running"
            conn.execute(
                "UPDATE download_jobs SET status=?, completed=?, failed=?, updated_at=? WHERE id=?",
                (job_status, counts["completed"] or 0, (counts["failed"] or 0) + (counts["needs_login"] or 0), now, job_id),
            )

    def set_job_running(self, job_id: str) -> None:
        with self._lock, self.connect() as conn:
            conn.execute("UPDATE download_jobs SET status='running' WHERE id=?", (job_id,))

    def prepare_retry(self, job_id: str, paper_id: str) -> dict[str, Any] | None:
        now = datetime.now(UTC).isoformat()
        with self._lock, self.connect() as conn:
            row = conn.execute(
                """
                SELECT p.data_json
                FROM download_items i
                JOIN download_jobs j ON j.id=i.job_id
                JOIN papers p ON p.search_id=j.search_id AND p.paper_id=i.paper_id
                WHERE i.job_id=? AND i.paper_id=? AND i.status='needs_login'
                """,
                (job_id, paper_id),
            ).fetchone()
            if not row:
                return None
            conn.execute(
                "UPDATE download_items SET status='checking_zotero', message=?, file_path='', zotero_key='' WHERE job_id=? AND paper_id=?",
                ("正在检查 Zotero 是否已有相同 DOI。", job_id, paper_id),
            )
            counts = conn.execute(
                "SELECT SUM(status='complete') completed, SUM(status='failed') failed, SUM(status='needs_login') needs_login FROM download_items WHERE job_id=?",
                (job_id,),
            ).fetchone()
            conn.execute(
                "UPDATE download_jobs SET status='running', completed=?, failed=?, updated_at=? WHERE id=?",
                (counts["completed"] or 0, (counts["failed"] or 0) + (counts["needs_login"] or 0), now, job_id),
            )
        return json.loads(row["data_json"])

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock, self.connect() as conn:
            job = conn.execute("SELECT * FROM download_jobs WHERE id=?", (job_id,)).fetchone()
            if not job:
                return None
            items = conn.execute("SELECT * FROM download_items WHERE job_id=? ORDER BY rowid", (job_id,)).fetchall()
        result = dict(job)
        result["items"] = [dict(item) for item in items]
        return result
