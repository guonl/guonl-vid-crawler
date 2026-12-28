from __future__ import annotations

import shutil
import threading
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..config import Config
from ..db import Database
from ..resolve.chain import resolve_url
from ..resolve.ytdlp_engine import ResolveError, guess_site
from ..tools import probe_duration
from ..util import classify_error, is_retryable, json_dumps, json_loads
from .downloader import Control, DownloadCancelled, Downloader, DownloadPaused
from .library import Library
from .organizer import cleanup_staging, place

ACTIVE = ("DOWNLOADING", "MERGING", "RESOLVING")
FINISHED = ("COMPLETED", "FAILED", "CANCELED", "NEED_LOGIN")
MUSIC_LEVELS = {"lossless", "exhigh", "higher", "standard"}


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def task_kind(task: dict, meta: dict | None = None) -> str:
    """Classify a task as 'video' or 'music'."""
    raw = str(task.get("kind") or "").strip().lower()
    if raw in ("video", "music"):
        return raw
    if meta is None:
        meta = json_loads(task.get("meta"), {})
    if isinstance(meta, dict) and meta.get("music"):
        return "music"
    if task.get("audio_only"):
        return "music"
    if str(task.get("format_selector") or "").strip().lower() in MUSIC_LEVELS:
        return "music"
    return "video"


class TaskManager:
    def __init__(self, config: Config, db: Database):
        self.config = config
        self.db = db
        self.downloader = Downloader(config)
        self.library = Library(config, db)
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._active: dict[str, str] = {}        # task_id -> normalized site
        self._controls: dict[str, Control] = {}
        self._resolving: set[str] = set()
        self._pool = ThreadPoolExecutor(
            max_workers=max(6, config.concurrency + 4), thread_name_prefix="vidc-dl"
        )
        self._resolve_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="vidc-rs")
        self._last_disk_check = 0.0
        self._disk_ok = True

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        self.config.download_dir.mkdir(parents=True, exist_ok=True)
        # anything left mid-flight from a previous run goes back to the queue
        self.db.execute(
            "UPDATE tasks SET status = 'QUEUED' WHERE status IN ('DOWNLOADING', 'MERGING', 'RESOLVING')"
        )
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="vidc-scheduler", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            for control in self._controls.values():
                control.pause.set()
        if self._thread:
            self._thread.join(timeout=3)
        # let workers notice the pause and persist their own state
        deadline = time.time() + 5
        while time.time() < deadline:
            with self._lock:
                if not self._active:
                    break
            time.sleep(0.1)
        with self._lock:
            remaining = list(self._active.keys())
            self._active.clear()
        for task_id in remaining:
            # unfinished work is resumed automatically on next start
            self.db.update_task(task_id, status="QUEUED")
        self._pool.shutdown(wait=False, cancel_futures=True)
        self._resolve_pool.shutdown(wait=False, cancel_futures=True)

    # ------------------------------------------------------------------ add
    def add_tasks(
        self,
        urls: list[str],
        *,
        fmt: str = "1080p",
        audio_only: bool = False,
        container: str = "mp4",
        subs: list[str] | None = None,
        output_dir: str = "",
        expand_playlist: bool = True,
        http_headers: dict | None = None,
        force: bool = False,
    ) -> list[dict]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in urls:
            url = (raw or "").strip()
            if not url or url.startswith("#"):
                continue
            if url in seen:
                continue
            seen.add(url)
            cleaned.append(url)

        results: list[dict] = []
        targets: list[tuple[str, dict | None, str | None]] = []
        for url in cleaned:
            existing = self.db.query_one(
                "SELECT id, status FROM tasks WHERE url = ? AND status NOT IN "
                "('COMPLETED', 'FAILED', 'CANCELED', 'NEED_LOGIN') LIMIT 1",
                (url,),
            )
            if existing:
                results.append({
                    "url": url, "ok": False, "skipped": True,
                    "error": f"已在队列中（{existing['status']}）", "task_ids": [],
                })
                continue
            try:
                info = resolve_url(
                    url, self.config, playlist=expand_playlist, headers=http_headers
                )
            except ResolveError as exc:
                if force and url.lower().startswith(("http://", "https://")):
                    task_id = self._create_task(
                        url,
                        fmt=fmt, audio_only=audio_only, container=container,
                        subs=subs, output_dir=output_dir,
                        title=url.rstrip("/").rsplit("/", 1)[-1] or "stream",
                        uploader="", duration=0, thumbnail="",
                        site=guess_site(url) or "stream",
                        meta={"http_headers": http_headers or {}},
                    )
                    results.append({
                        "url": url, "ok": True, "skipped": False,
                        "title": "直接视频流", "task_ids": [task_id], "count": 1,
                        "kind": "video",
                    })
                else:
                    results.append({
                        "url": url, "ok": False, "skipped": False,
                        "error": str(exc), "task_ids": [],
                    })
                continue
            except Exception as exc:  # pragma: no cover - defensive
                results.append({
                    "url": url, "ok": False, "skipped": False,
                    "error": f"{type(exc).__name__}: {exc}", "task_ids": [],
                })
                continue
            targets.append((url, info, None))

        for url, info, _ in targets:
            if not info:
                continue
            if info.get("is_playlist"):
                entries = info.get("entries") or []
                if expand_playlist and entries:
                    ids = []
                    for entry in entries:
                        entry_url = entry.get("url")
                        if not entry_url:
                            continue
                        ids.append(self._create_task(
                            entry_url,
                            fmt=fmt, audio_only=audio_only, container=container,
                            subs=subs, output_dir=output_dir,
                            title=entry.get("title") or "",
                            uploader=entry.get("uploader") or info.get("uploader") or "",
                            duration=entry.get("duration") or 0,
                            thumbnail=entry.get("thumbnail") or "",
                            site=guess_site(entry_url) or info.get("site", ""),
                        ))
                    results.append({
                        "url": url, "ok": True, "skipped": False,
                        "title": info.get("title") or "播放列表",
                        "task_ids": ids, "count": len(ids), "kind": "video",
                    })
                    continue
                results.append({
                    "url": url, "ok": False, "skipped": False,
                    "error": "这是一个播放列表，但没有解析到可下载的条目", "task_ids": [],
                })
                continue

            info_meta = info.get("meta") or {}
            meta_headers = dict(info_meta.get("http_headers") or {})
            if http_headers:
                meta_headers.update(http_headers)
            task_meta: dict = {"http_headers": meta_headers}
            if info_meta.get("dash"):
                task_meta["dash"] = info_meta["dash"]
            if info_meta.get("music"):
                task_meta["music"] = info_meta["music"]
            task_id = self._create_task(
                url,
                fmt=fmt, audio_only=audio_only, container=container,
                subs=subs, output_dir=output_dir,
                title=info.get("title") or "",
                uploader=info.get("uploader") or "",
                duration=info.get("duration") or 0,
                thumbnail=info.get("thumbnail") or "",
                site=info.get("site") or guess_site(url),
                meta=task_meta,
            )
            results.append({
                "url": url, "ok": True, "skipped": False,
                "title": info.get("title") or "", "task_ids": [task_id], "count": 1,
                "kind": task_kind(
                    {"audio_only": audio_only, "format_selector": "audio" if audio_only else fmt},
                    task_meta,
                ),
            })
        return results

    def _create_task(
        self, url: str, *, fmt: str, audio_only: bool, container: str,
        subs: list[str] | None, output_dir: str, title: str, uploader: str,
        duration: float, thumbnail: str, site: str, meta: dict | None = None,
    ) -> str:
        task_id = new_id()
        staging = self.config.download_dir / ".incomplete" / task_id
        staging.mkdir(parents=True, exist_ok=True)
        now = time.time()
        self.db.execute(
            """
            INSERT INTO tasks (
                id, url, status, site, title, uploader, duration, thumbnail,
                format_selector, audio_only, container, subs, output_dir,
                staging_dir, meta, created_at, updated_at
            ) VALUES (?, ?, 'QUEUED', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                task_id, url, site or "", title or "", uploader or "",
                float(duration or 0), thumbnail or "",
                "audio" if audio_only else (fmt or "1080p"),
                1 if audio_only else 0, (container or "mp4").lower(),
                json_dumps(list(subs or [])), output_dir or "",
                str(staging), json_dumps(meta or {}), now, now,
            ),
        )
        return task_id

    # -------------------------------------------------------------- scheduler
    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._schedule_once()
            except Exception as exc:  # pragma: no cover - scheduler must not die
                print(f"[vidc] scheduler error: {exc}")
            self._stop.wait(0.5)

    def _schedule_once(self) -> None:
        now = time.time()
        with self._lock:
            site_counts = Counter(self._active.values())
            active_count = len(self._active)

        for task in self.db.pending_tasks(5):
            with self._lock:
                if task["id"] in self._resolving:
                    continue
                self._resolving.add(task["id"])
            self._resolve_pool.submit(self._run_resolve, task["id"])

        if active_count >= self.config.concurrency or not self._has_disk_space():
            return

        for task in self.db.queued_tasks(50):
            if task.get("next_retry_at") and task["next_retry_at"] > now:
                continue
            site = (task.get("site") or "other").lower()
            with self._lock:
                if len(self._active) >= self.config.concurrency:
                    break
                if task["id"] in self._active:
                    continue
                if site_counts.get(site, 0) >= self.config.per_site_concurrency:
                    continue
                self._active[task["id"]] = site
                site_counts[site] += 1
            try:
                self._pool.submit(self._run_download, task["id"])
            except RuntimeError:
                self._release(task["id"])
                break

    def _run_resolve(self, task_id: str) -> None:
        try:
            task = self.db.get_task(task_id)
            if not task or task["status"] != "PENDING":
                return
            self.db.update_task(task_id, status="RESOLVING")
            try:
                info = resolve_url(task["url"], self.config, playlist=False)
            except ResolveError as exc:
                message = str(exc)
                self.db.update_task(
                    task_id, status=classify_error(message), error=message,
                    finished_at=time.time(),
                )
                return
            self.db.update_task(
                task_id, status="QUEUED",
                title=info.get("title") or task.get("title") or "",
                uploader=info.get("uploader") or task.get("uploader") or "",
                duration=info.get("duration") or task.get("duration") or 0,
                thumbnail=info.get("thumbnail") or task.get("thumbnail") or "",
                site=info.get("site") or task.get("site") or guess_site(task["url"]),
                error="",
            )
        except Exception as exc:  # pragma: no cover
            self.db.update_task(task_id, status="FAILED", error=str(exc))
        finally:
            with self._lock:
                self._resolving.discard(task_id)

    def _run_download(self, task_id: str) -> None:
        control = Control.make()
        with self._lock:
            self._controls[task_id] = control
        try:
            task = self.db.get_task(task_id)
            if not task or task["status"] != "QUEUED":
                return
            task = dict(task)
            task["meta"] = json_loads(task.get("meta"), {})
            task["subs"] = json_loads(task.get("subs"), [])
            self.db.update_task(
                task_id, status="DOWNLOADING", started_at=time.time(),
                error="", progress=0, downloaded_bytes=0, speed=0, eta=0,
            )

            last_write = [0.0]

            def on_progress(payload: dict) -> None:
                current = time.time()
                if current - last_write[0] < 0.5 and payload.get("progress", 0) < 99.9:
                    return
                last_write[0] = current
                self.db.update_task(task_id, **payload, status="DOWNLOADING")

            def on_stage(stage: str) -> None:
                self.db.update_task(task_id, status=stage)

            result = self.downloader.download(task, control, on_progress, on_stage)
            final, duplicate = place(
                result.path, result.info, self.config, task.get("output_dir") or ""
            )
            if duplicate:
                cleanup_staging(Path(task["staging_dir"]))

            info = result.info or {}
            notes = [result.warning] if result.warning else []
            expected = float(info.get("duration") or 0)
            actual = probe_duration(final)
            if expected and actual and abs(actual - expected) > max(5, expected * 0.05):
                notes.append(f"时长校验不一致：期望 {expected:.0f}s，实际 {actual:.0f}s")
            note = "；".join(notes)

            self.db.update_task(
                task_id, status="COMPLETED",
                title=info.get("title") or task.get("title") or final.stem,
                uploader=info.get("uploader") or task.get("uploader") or "",
                duration=float(info.get("duration") or task.get("duration") or 0),
                thumbnail=info.get("thumbnail") or task.get("thumbnail") or "",
                output_path=str(final), total_bytes=result.size,
                downloaded_bytes=result.size, progress=100, speed=0, eta=0,
                log=note, finished_at=time.time(), error="",
            )
            self.library.add(
                {**task, "title": info.get("title") or task.get("title") or final.stem},
                final, result.size,
            )
        except DownloadPaused:
            self.db.update_task(task_id, status="PAUSED")
        except DownloadCancelled:
            self.db.update_task(task_id, status="CANCELED", finished_at=time.time())
        except Exception as exc:
            self._handle_failure(task_id, exc)
        finally:
            with self._lock:
                self._controls.pop(task_id, None)
                self._active.pop(task_id, None)

    def _handle_failure(self, task_id: str, exc: Exception) -> None:
        task = self.db.get_task(task_id)
        if not task:
            return
        message = str(exc) or type(exc).__name__
        retries = int(task.get("retries") or 0)
        if is_retryable(message) and retries < self.config.max_retries:
            delay = min(60, 5 * (2 ** retries))
            self.db.update_task(
                task_id, status="QUEUED", retries=retries + 1,
                next_retry_at=time.time() + delay, error=message,
            )
            return
        self.db.update_task(
            task_id, status=classify_error(message), error=message,
            finished_at=time.time(),
        )

    def _release(self, task_id: str) -> None:
        with self._lock:
            self._active.pop(task_id, None)
            self._controls.pop(task_id, None)

    def _has_disk_space(self) -> bool:
        now = time.time()
        if now - self._last_disk_check < 30:
            return self._disk_ok
        self._last_disk_check = now
        try:
            usage = shutil.disk_usage(self.config.download_dir)
            self._disk_ok = usage.free >= float(self.config.get("download.min_free_gb", 1)) * 1e9
        except OSError:
            self._disk_ok = True
        return self._disk_ok

    # --------------------------------------------------------------- actions
    def pause(self, task_id: str) -> bool:
        task = self.db.get_task(task_id)
        if not task:
            return False
        if task["status"] in ("QUEUED", "PENDING"):
            self.db.update_task(task_id, status="PAUSED")
            return True
        if task["status"] in ("DOWNLOADING", "MERGING"):
            with self._lock:
                control = self._controls.get(task_id)
            if control:
                control.pause.set()
            return True
        return False

    def resume(self, task_id: str) -> bool:
        task = self.db.get_task(task_id)
        if not task:
            return False
        if task["status"] == "PAUSED":
            self.db.update_task(task_id, status="QUEUED", next_retry_at=0)
            return True
        if task["status"] in ("FAILED", "NEED_LOGIN", "CANCELED"):
            return self.retry(task_id)
        return False

    def retry(self, task_id: str) -> bool:
        task = self.db.get_task(task_id)
        if not task:
            return False
        if task["status"] in ACTIVE:
            return False
        self.db.update_task(
            task_id, status="QUEUED", retries=0, next_retry_at=0,
            error="", progress=0, downloaded_bytes=0, speed=0, eta=0,
        )
        return True

    def cancel(self, task_id: str) -> bool:
        task = self.db.get_task(task_id)
        if not task:
            return False
        with self._lock:
            control = self._controls.get(task_id)
        if control:
            control.cancel.set()
            return True
        if task["status"] in ACTIVE:
            self.db.update_task(task_id, status="CANCELED")
            return True
        if task["status"] in ("QUEUED", "PENDING", "PAUSED"):
            self.db.update_task(task_id, status="CANCELED", finished_at=time.time())
            return True
        return False

    def delete(self, task_id: str, delete_file: bool = False) -> bool:
        task = self.db.get_task(task_id)
        if not task:
            return False
        with self._lock:
            control = self._controls.get(task_id)
        if control:
            control.cancel.set()
            for _ in range(50):
                with self._lock:
                    if task_id not in self._active:
                        break
                time.sleep(0.1)
        if delete_file:
            path = Path(task.get("output_path") or "")
            if path.is_file() and self._inside_download_dir(path):
                try:
                    path.unlink()
                except OSError:
                    pass
        cleanup_staging(Path(task["staging_dir"]))
        self.db.delete_task(task_id)
        return True

    def pause_all(self) -> int:
        count = 0
        for task in self.db.list_tasks(limit=5000):
            if task["status"] in ("QUEUED", "PENDING", "DOWNLOADING", "MERGING"):
                if self.pause(task["id"]):
                    count += 1
        return count

    def resume_all(self) -> int:
        count = 0
        for task in self.db.list_tasks("PAUSED", limit=5000):
            self.db.update_task(task["id"], status="QUEUED", next_retry_at=0)
            count += 1
        return count

    def retry_failed(self) -> int:
        count = 0
        for status in ("FAILED", "NEED_LOGIN", "CANCELED"):
            for task in self.db.list_tasks(status, limit=5000):
                self.retry(task["id"])
                count += 1
        return count

    def clear_completed(self) -> int:
        row = self.db.query_one("SELECT COUNT(*) AS n FROM tasks WHERE status = 'COMPLETED'")
        self.db.execute("DELETE FROM tasks WHERE status = 'COMPLETED'")
        return int(row["n"]) if row else 0

    # ------------------------------------------------------------- snapshots
    def stats(self) -> dict:
        counts = self.db.counts()
        with self._lock:
            active = len(self._active)
        return {
            "counts": counts,
            "active": active,
            "queued": counts.get("QUEUED", 0) + counts.get("PENDING", 0),
            "total": sum(counts.values()),
        }

    def snapshot(self, limit: int = 300) -> dict:
        tasks = public_tasks(self.db, self.db.list_tasks(limit=limit))
        return {
            "tasks": tasks,
            "stats": self.stats(),
            "server_time": time.time(),
            "library": self.library.stats(),
        }

    def _inside_download_dir(self, path: Path) -> bool:
        for root in (self.config.download_dir, self.config.music_dir):
            try:
                path.resolve().relative_to(root)
                return True
            except ValueError:
                continue
        return False


def public_task(task: dict) -> dict:
    out = dict(task)
    out["subs"] = json_loads(out.get("subs"), [])
    meta = json_loads(out.get("meta"), {})
    out["kind"] = task_kind(out, meta)
    out["meta"] = {"webpage_url": meta.get("webpage_url", "")}
    out["note"] = out.pop("log", "")
    return out


def public_tasks(db, tasks: list[dict]) -> list[dict]:
    """Serialize tasks and attach the library media id backing each file."""
    rows = db.query("SELECT id, task_id, path FROM media")
    by_path = {str(row["path"]): row["id"] for row in rows}
    by_task: dict[str, int] = {}
    for row in rows:
        task_id = str(row["task_id"] or "")
        if task_id and task_id not in by_task:
            by_task[task_id] = row["id"]
    out = []
    for task in tasks:
        pub = public_task(task)
        pub["media_id"] = (
            by_path.get(str(task.get("output_path") or ""))
            or by_task.get(str(task.get("id") or ""))
            or 0
        )
        out.append(pub)
    return out
