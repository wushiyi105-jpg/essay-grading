"""SQLite store for graded essay sheets, keyed by (case_id, input_sha256)."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

DEFAULT_DB = "build/essay-grading.sqlite3"


def db_path() -> Path:
    return Path(os.environ.get("ESSAY_GRADING_DB") or DEFAULT_DB)

SCHEMA = """
CREATE TABLE IF NOT EXISTS sheets (
    case_id TEXT NOT NULL,
    input_sha256 TEXT NOT NULL,
    review_id TEXT NOT NULL,
    status TEXT NOT NULL,
    total REAL NOT NULL,
    band TEXT NOT NULL,
    payload TEXT NOT NULL,
    sheet_markdown TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (case_id, input_sha256)
);
"""


class Store:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path)
        conn.row_factory = sqlite3.Row
        return conn

    def upsert(self, payload: dict[str, Any], sheet_markdown: str, now: str) -> None:
        facts = payload["facts"]
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sheets (case_id, input_sha256, review_id, status, total, band,
                                    payload, sheet_markdown, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(case_id, input_sha256) DO UPDATE SET
                    review_id = excluded.review_id,
                    status = excluded.status,
                    total = excluded.total,
                    band = excluded.band,
                    payload = excluded.payload,
                    sheet_markdown = excluded.sheet_markdown,
                    updated_at = excluded.updated_at
                """,
                (
                    payload["case_id"],
                    payload["input_sha256"],
                    payload["review_id"],
                    payload["status"],
                    float(facts["scores"]["total"]),
                    facts["scores"]["band"],
                    json.dumps(payload, ensure_ascii=False, sort_keys=True),
                    sheet_markdown,
                    now,
                    now,
                ),
            )

    def get(self, review_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT payload, sheet_markdown FROM sheets WHERE review_id = ?", (review_id,)
            ).fetchone()
        if row is None:
            return None
        return {
            "payload": json.loads(row["payload"]),
            "sheet_markdown": row["sheet_markdown"],
        }

    def list_reviews(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT case_id, input_sha256, review_id, status, total, band, updated_at "
                "FROM sheets ORDER BY updated_at DESC"
            ).fetchall()
        return [dict(row) for row in rows]

    def summary(self) -> dict[str, Any]:
        rows = self.list_reviews()
        return {
            "reviews": len(rows),
            "confirmed": sum(1 for row in rows if row["status"] == "confirmed"),
            "avg_total": round(sum(row["total"] for row in rows) / len(rows), 1) if rows else 0.0,
        }
