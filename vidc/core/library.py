from __future__ import annotations

import time
from pathlib import Path

from ..config import Config
from ..db import Database
from ..util import MEDIA_EXTS


class Library:
    def __init__(self, config: Config, db: Database):
        self.config = config
        self.db = db

    def add(self, task: dict, path: Path, size: int) -> None:
        site = (task.get("site") or "").strip()
        title = (task.get("title") or "").strip() or path.stem
        self.db.execute(
            """
            INSERT INTO media (task_id, site, title, uploader, duration, path, size, format,
                               thumbnail, downloaded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(path) DO UPDATE SET
                task_id=excluded.task_id, site=excluded.site, title=excluded.title,
                uploader=excluded.uploader, duration=excluded.duration,
                size=excluded.size, format=excluded.format,
                thumbnail=excluded.thumbnail, downloaded_at=excluded.downloaded_at
            """,
            (
                task.get("id", ""), site, title, task.get("uploader", ""),
                float(task.get("duration") or 0), str(path), int(size),
                path.suffix.lstrip(".").lower(), task.get("thumbnail", ""),
                time.time(),
            ),
        )

    def search(self, query: str = "", site: str = "", limit: int = 200) -> list[dict]:
        sql = "SELECT * FROM media WHERE 1=1"
        params: list = []
        if query:
            sql += " AND (title LIKE ? OR uploader LIKE ? OR path LIKE ?)"
            like = f"%{query}%"
            params += [like, like, like]
        if site:
            sql += " AND lower(site) = ?"
            params.append(site.lower())
        sql += " ORDER BY downloaded_at DESC LIMIT ?"
        params.append(max(1, min(limit, 2000)))
        rows = self.db.query(sql, params)
        items = []
        for row in rows:
            item = dict(row)
            path = Path(item["path"])
            item["exists"] = path.exists()
            items.append(item)
        return items

    def get(self, media_id: int) -> dict | None:
        row = self.db.query_one("SELECT * FROM media WHERE id = ?", (media_id,))
        return dict(row) if row else None

    def delete(self, media_id: int, delete_file: bool = False) -> bool:
        item = self.get(media_id)
        if not item:
            return False
        path = Path(item["path"])
        if delete_file and self._inside_download_dir(path):
            try:
                path.unlink()
            except OSError:
                pass
        self.db.execute("DELETE FROM media WHERE id = ?", (media_id,))
        return True

    def rebuild(self) -> dict:
        """Scan the download directory and index media files that are missing."""
        root = self.config.download_dir
        added = 0
        skipped = 0
        if not root.exists():
            return {"added": 0, "skipped": 0, "root": str(root)}
        known = {row["path"] for row in self.db.query("SELECT path FROM media")}
        for path in root.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in MEDIA_EXTS:
                continue
            if str(path) in known:
                skipped += 1
                continue
            try:
                rel = path.relative_to(root)
                parts = rel.parts
                site = parts[0] if len(parts) > 2 else ""
                uploader = parts[1] if len(parts) > 2 else ""
                stat = path.stat()
                self.db.execute(
                    """
                    INSERT OR IGNORE INTO media
                        (task_id, site, title, uploader, duration, path, size, format,
                         thumbnail, downloaded_at)
                    VALUES ('', ?, ?, ?, 0, ?, ?, ?, '', ?)
                    """,
                    (site, path.stem, uploader, str(path), stat.st_size,
                     path.suffix.lstrip("."), stat.st_mtime),
                )
                added += 1
            except OSError:
                continue
        return {"added": added, "skipped": skipped, "root": str(root)}

    def sites(self) -> list[dict]:
        rows = self.db.query(
            """
            SELECT site, COUNT(*) AS n FROM media
            WHERE TRIM(COALESCE(site, '')) <> ''
            GROUP BY lower(site)
            ORDER BY n DESC, site COLLATE NOCASE
            """
        )
        return [{"site": row["site"], "count": row["n"]} for row in rows]

    def stats(self) -> dict:
        row = self.db.query_one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(size), 0) AS total FROM media"
        )
        return {"count": row["n"] if row else 0, "bytes": row["total"] if row else 0}

    def _inside_download_dir(self, path: Path) -> bool:
        try:
            path.resolve().relative_to(self.config.download_dir)
            return True
        except ValueError:
            return False
