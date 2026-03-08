from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from typing import Any

from app.config import settings


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_connection() -> sqlite3.Connection:
    settings.ensure_dirs()
    connection = sqlite3.connect(settings.db_path, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    with get_connection() as connection:
        connection.execute("PRAGMA journal_mode=WAL;")
        connection.execute("PRAGMA synchronous=NORMAL;")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                id TEXT PRIMARY KEY,
                source_url TEXT NOT NULL,
                source_kind TEXT NOT NULL DEFAULT 'remote',
                source_path TEXT,
                status TEXT NOT NULL,
                output_kind TEXT NOT NULL,
                title TEXT,
                media_type TEXT,
                duration REAL,
                progress_percent INTEGER NOT NULL DEFAULT 0,
                file_path TEXT,
                public_path TEXT,
                error_message TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                expires_at TEXT
            )
            """
        )
        _ensure_column(connection, "jobs", "source_kind", "TEXT NOT NULL DEFAULT 'remote'")
        _ensure_column(connection, "jobs", "source_path", "TEXT")
        connection.commit()


def _ensure_column(connection: sqlite3.Connection, table_name: str, column_name: str, column_sql: str) -> None:
    existing_columns = {
        row["name"] for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    }
    if column_name not in existing_columns:
        connection.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_sql}")


def create_job(
    job_id: str,
    source_url: str,
    output_kind: str,
    status: str = "queued",
    source_kind: str = "remote",
    source_path: str | None = None,
) -> None:
    timestamp = utcnow_iso()
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO jobs (
                id, source_url, source_kind, source_path, status, output_kind, progress_percent, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (job_id, source_url, source_kind, source_path, status, output_kind, 0, timestamp, timestamp),
        )
        connection.commit()


def update_job(job_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = utcnow_iso()
    assignments = ", ".join(f"{key} = ?" for key in fields)
    values = list(fields.values()) + [job_id]
    with get_connection() as connection:
        connection.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", values)
        connection.commit()


def get_job(job_id: str) -> dict[str, Any] | None:
    with get_connection() as connection:
        row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if not row:
        return None
    job = dict(row)
    if "source_url" not in job or not job["source_url"]:
        job["source_url"] = "unknown"
    return job


def mark_expired_jobs(now_iso: str) -> int:
    with get_connection() as connection:
        result = connection.execute(
            """
            UPDATE jobs
            SET status = 'expired', updated_at = ?
            WHERE status = 'completed' AND expires_at IS NOT NULL AND expires_at <= ?
            """,
            (now_iso, now_iso),
        )
        connection.commit()
        return result.rowcount


def list_expired_files(now_iso: str) -> list[dict[str, Any]]:
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id, file_path, source_path, source_kind
            FROM jobs
            WHERE expires_at IS NOT NULL AND expires_at <= ?
            """,
            (now_iso,),
        ).fetchall()
    return [dict(row) for row in rows]


def clear_source_path(job_id: str) -> None:
    with get_connection() as connection:
        connection.execute(
            "UPDATE jobs SET source_path = NULL, updated_at = ? WHERE id = ?",
            (utcnow_iso(), job_id),
        )
        connection.commit()


# ---------------------------------------------------------------------------
# List & delete
# ---------------------------------------------------------------------------

def list_jobs(page: int = 1, per_page: int = 20) -> tuple[list[dict[str, Any]], int]:
    offset = (page - 1) * per_page
    with get_connection() as connection:
        total_row = connection.execute("SELECT COUNT(*) AS cnt FROM jobs").fetchone()
        total = total_row["cnt"] if total_row else 0
        rows = connection.execute(
            "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (per_page, offset),
        ).fetchall()
    job_list = []
    for r in rows:
        job = dict(r)
        if "source_url" not in job or not job["source_url"]:
            job["source_url"] = "unknown"
        job_list.append(job)
    return job_list, total


def delete_job(job_id: str) -> bool:
    with get_connection() as connection:
        result = connection.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        connection.commit()
        return result.rowcount > 0
