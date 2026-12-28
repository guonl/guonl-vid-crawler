from __future__ import annotations

import time
from pathlib import Path

from ..config import Config
from ..db import Database
from ..util import AUDIO_EXTS, MEDIA_EXTS


def _kind_clause(kind: str) -> tuple[str, list]:
    kind = (kind or "").strip().lower()
    if kind not in ("music", "video"):
        return "", []
    exts = sorted(AUDIO_EXTS)
    match = "(" + " OR ".join("lower(path) LIKE ?" for _ in exts) + ")"
    params = [f"%{ext}" for ext in exts]
    return (f" AND {match}", params) if kind == "music" else (f" AND NOT {match}", params)


def media_kind(path: str) -> str:
    suffix = Path(path).suffix.lower()
    return "music" if suffix in AUDIO_EXTS else "video"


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

    def search(
        self, query: str = "", site: str = "", limit: int = 200, kind: str = ""
    ) -> list[dict]:
        sql = "SELECT * FROM media WHERE 1=1"
        params: list = []
        clause, clause_params = _kind_clause(kind)
        if clause:
            sql += clause
            params += clause_params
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
            item["kind"] = media_kind(item["path"])
            items.append(item)
        return items

    def get(self, media_id: int) -> dict | None:
        row = self.db.query_one("SELECT * FROM media WHERE id = ?", (media_id,))
        if not row:
            return None
        item = dict(row)
        item["kind"] = media_kind(item["path"])
        return item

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

    def roots(self) -> list[Path]:
        roots: list[Path] = []
        for candidate in (self.config.download_dir, self.config.music_dir):
            if candidate not in roots:
                roots.append(candidate)
        return roots

    def rebuild(self) -> dict:
        """Scan the video and music directories and index missing media files."""
        roots = self.roots()
        added = 0
        skipped = 0
        known = {row["path"] for row in self.db.query("SELECT path FROM media")}
        for root in roots:
            if not root.exists():
                continue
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
        return {
            "added": added,
            "skipped": skipped,
            "root": str(roots[0]) if roots else "",
            "roots": [str(root) for root in roots],
        }

    def sites(self, kind: str = "") -> list[dict]:
        clause, params = _kind_clause(kind)
        rows = self.db.query(
            "SELECT site, COUNT(*) AS n FROM media WHERE TRIM(COALESCE(site, '')) <> ''"
            + clause
            + " GROUP BY lower(site) ORDER BY n DESC, site COLLATE NOCASE",
            params,
        )
        return [{"site": row["site"], "count": row["n"]} for row in rows]

    def stats(self) -> dict:
        row = self.db.query_one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(size), 0) AS total FROM media"
        )
        music_clause, music_params = _kind_clause("music")
        music = self.db.query_one(
            "SELECT COUNT(*) AS n, COALESCE(SUM(size), 0) AS total FROM media WHERE 1=1"
            + music_clause,
            music_params,
        )
        total_count = row["n"] if row else 0
        total_bytes = row["total"] if row else 0
        music_count = music["n"] if music else 0
        music_bytes = music["total"] if music else 0
        return {
            "count": total_count,
            "bytes": total_bytes,
            "music_count": music_count,
            "music_bytes": music_bytes,
            "video_count": max(0, total_count - music_count),
            "video_bytes": max(0, total_bytes - music_bytes),
        }

    def _inside_download_dir(self, path: Path) -> bool:
        for root in self.roots():
            try:
                path.resolve().relative_to(root)
                return True
            except ValueError:
                continue
        return False
