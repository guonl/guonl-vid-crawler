from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id                TEXT PRIMARY KEY,
    url               TEXT NOT NULL,
    status            TEXT NOT NULL DEFAULT 'PENDING',
    site              TEXT NOT NULL DEFAULT '',
    title             TEXT NOT NULL DEFAULT '',
    uploader          TEXT NOT NULL DEFAULT '',
    duration          REAL NOT NULL DEFAULT 0,
    thumbnail         TEXT NOT NULL DEFAULT '',
    format_selector   TEXT NOT NULL DEFAULT '',
    audio_only        INTEGER NOT NULL DEFAULT 0,
    container         TEXT NOT NULL DEFAULT 'mp4',
    subs              TEXT NOT NULL DEFAULT '[]',
    output_dir        TEXT NOT NULL DEFAULT '',
    output_path       TEXT NOT NULL DEFAULT '',
    staging_dir       TEXT NOT NULL DEFAULT '',
    total_bytes       INTEGER NOT NULL DEFAULT 0,
    downloaded_bytes  INTEGER NOT NULL DEFAULT 0,
    progress          REAL NOT NULL DEFAULT 0,
    speed             REAL NOT NULL DEFAULT 0,
    eta               INTEGER NOT NULL DEFAULT 0,
    retries           INTEGER NOT NULL DEFAULT 0,
    next_retry_at     REAL NOT NULL DEFAULT 0,
    error             TEXT NOT NULL DEFAULT '',
    log               TEXT NOT NULL DEFAULT '',
    meta              TEXT NOT NULL DEFAULT '{}',
    created_at        REAL NOT NULL DEFAULT 0,
    updated_at        REAL NOT NULL DEFAULT 0,
    started_at        REAL NOT NULL DEFAULT 0,
    finished_at       REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_created ON tasks(created_at);

CREATE TABLE IF NOT EXISTS media (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id        TEXT NOT NULL DEFAULT '',
    site           TEXT NOT NULL DEFAULT '',
    title          TEXT NOT NULL DEFAULT '',
    uploader       TEXT NOT NULL DEFAULT '',
    duration       REAL NOT NULL DEFAULT 0,
    path           TEXT NOT NULL UNIQUE,
    size           INTEGER NOT NULL DEFAULT 0,
    format         TEXT NOT NULL DEFAULT '',
    thumbnail      TEXT NOT NULL DEFAULT '',
    downloaded_at  REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_media_title ON media(title);
CREATE INDEX IF NOT EXISTS idx_media_site ON media(site);
"""


class Database:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self.conn.row_factory = sqlite3.Row
        with self._lock:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.executescript(SCHEMA)
            self.conn.commit()

    # ---------------------------------------------------------------- basics
    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self.conn.execute(sql, tuple(params))
            self.conn.commit()
            return cur

    def executemany(self, sql: str, seq: Iterable[Iterable[Any]]) -> sqlite3.Cursor:
        with self._lock:
            cur = self.conn.executemany(sql, [tuple(row) for row in seq])
            self.conn.commit()
            return cur

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return list(self.conn.execute(sql, tuple(params)).fetchall())

    def query_one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(sql, tuple(params)).fetchone()

    @contextmanager
    def transaction(self):
        with self._lock:
            try:
                yield self.conn
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def close(self) -> None:
        with self._lock:
            self.conn.close()

    # ----------------------------------------------------------------- tasks
    def get_task(self, task_id: str) -> dict | None:
        row = self.query_one("SELECT * FROM tasks WHERE id = ?", (task_id,))
        return dict(row) if row else None

    def list_tasks(self, status: str | None = None, limit: int = 500) -> list[dict]:
        if status:
            rows = self.query(
                "SELECT * FROM tasks WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                (status, limit),
            )
        else:
            rows = self.query(
                "SELECT * FROM tasks ORDER BY created_at DESC LIMIT ?", (limit,)
            )
        return [dict(r) for r in rows]

    def queued_tasks(self, limit: int = 100) -> list[dict]:
        rows = self.query(
            "SELECT * FROM tasks WHERE status = 'QUEUED' ORDER BY created_at ASC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in rows]

    def pending_tasks(self, limit: int = 20) -> list[dict]:
        rows = self.query(
            "SELECT * FROM tasks WHERE status = 'PENDING' ORDER BY created_at ASC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in rows]

    def update_task(self, task_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = fields.get("updated_at", _now())
        cols = ", ".join(f"{key} = ?" for key in fields)
        self.execute(
            f"UPDATE tasks SET {cols} WHERE id = ?",
            (*fields.values(), task_id),
        )

    def delete_task(self, task_id: str) -> None:
        self.execute("DELETE FROM tasks WHERE id = ?", (task_id,))

    # --------------------------------------------------------------- stats
    def counts(self) -> dict[str, int]:
        rows = self.query("SELECT status, COUNT(*) AS n FROM tasks GROUP BY status")
        return {row["status"]: row["n"] for row in rows}


def _now() -> float:
    import time

    return time.time()
