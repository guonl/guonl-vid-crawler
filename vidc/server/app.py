from __future__ import annotations

import asyncio
import importlib
import json
import mimetypes
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Iterator

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .. import __version__
from ..config import APP_DIR, Config
from ..core.cookies import CookieStore
from ..core.library import Library
from ..core.tasks import TaskManager, public_task, public_tasks
from ..core.thumbs import clear_covers, cover_path, image_mime
from ..core.trash import TrashError, move_to_trash
from ..db import Database
from ..doctor import run_checks
from ..resolve import adapters
from ..resolve.chain import resolve_url
from ..resolve.sniffer import SniffError, sniff
from ..resolve.ytdlp_engine import ResolveError, guess_site
from ..tools import open_path
from ..util import AUDIO_EXTS

WEB_DIR = Path(__file__).resolve().parent.parent / "web"

# Browsers only decode a subset of containers; the rest fall back to the
# system player, so tell the UI which formats it can stream.
BROWSER_PLAYABLE = {
    ".mp4", ".m4v", ".webm", ".mov", ".m4a", ".mp3", ".aac", ".ogg", ".opus",
    ".wav", ".flac",
}

_RANGE_RE = re.compile(r"bytes=(\d*)-(\d*)")
_MUSIC_ID_RE = re.compile(r"\[([0-9A-Za-z]{6,30})\]$")
_MUSIC_PROVIDERS = {"netease": "网易云音乐", "qqmusic": "QQ 音乐"}
_MUSIC_SITES = {"netease": "netease", "neteasemusic": "netease", "qqmusic": "qqmusic"}


def _media_mime(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    if guessed:
        return guessed
    ext = path.suffix.lower()
    return {
        ".mp4": "video/mp4",
        ".m4v": "video/mp4",
        ".mkv": "video/x-matroska",
        ".webm": "video/webm",
        ".mov": "video/quicktime",
        ".flv": "video/x-flv",
        ".ts": "video/mp2t",
        ".m4a": "audio/mp4",
        ".mp3": "audio/mpeg",
        ".aac": "audio/aac",
        ".wav": "audio/wav",
        ".opus": "audio/opus",
    }.get(ext, "application/octet-stream")


def _read_sidecar(path: Path, limit: int = 300_000) -> str | None:
    try:
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    text = text.strip("\ufeff \r\n")
    return text[:limit] if text else None


def _music_ref(db, item: dict, path: Path) -> dict | None:
    """Find the music provider and song id backing a library item.

    New tasks store ``meta.music`` with provider + id; older music tasks only
    have the site and the ``... [id]`` filename suffix.
    """
    site = str(item.get("site") or "").strip().lower()
    provider = _MUSIC_SITES.get(site, "")
    task_id = item.get("task_id")
    if task_id:
        row = db.query_one("SELECT meta FROM tasks WHERE id = ?", (task_id,))
        if row:
            try:
                meta = json.loads(row.get("meta") or "{}")
            except (TypeError, ValueError):
                meta = {}
            music = meta.get("music") if isinstance(meta, dict) else None
            if isinstance(music, dict) and music.get("id"):
                found = str(music.get("provider") or "").strip().lower()
                if found in _MUSIC_PROVIDERS:
                    return {"provider": found, "id": str(music["id"])}
                if provider:
                    return {"provider": provider, "id": str(music["id"])}
    if provider:
        match = _MUSIC_ID_RE.search(path.stem)
        if match:
            return {"provider": provider, "id": match.group(1)}
    return None


def _lyrics_song_id(db, item: dict, path: Path) -> str | None:
    ref = _music_ref(db, item, path)
    return ref["id"] if ref else None


def _parse_range(value: str, size: int) -> tuple[int, int] | None:
    """Parse a single-range header into an inclusive (start, end) pair."""
    match = _RANGE_RE.search(value or "")
    if not match:
        return None
    raw_start, raw_end = match.group(1), match.group(2)
    if raw_start:
        start = int(raw_start)
        end = int(raw_end) if raw_end else size - 1
    elif raw_end:
        start = max(0, size - int(raw_end))
        end = size - 1
    else:
        return None
    if start >= size or start > end:
        return None
    return start, min(end, size - 1)


def _iter_range(path: Path, start: int, length: int, chunk: int = 512 * 1024) -> Iterator[bytes]:
    with path.open("rb") as fh:
        fh.seek(start)
        remaining = length
        while remaining > 0:
            data = fh.read(min(chunk, remaining))
            if not data:
                break
            remaining -= len(data)
            yield data



class TaskCreate(BaseModel):
    urls: list[str] | str = Field(default_factory=list)
    format: str = "1080p"
    audio_only: bool = False
    container: str = "mp4"
    subs: list[str] = Field(default_factory=list)
    dir: str = ""
    expand_playlist: bool = True
    headers: dict[str, str] = Field(default_factory=dict)
    force: bool = False


class ResolveRequest(BaseModel):
    url: str
    playlist: bool = False


class SniffRequest(BaseModel):
    url: str
    wait: float = 8
    headers: dict[str, str] = Field(default_factory=dict)


class CookieImport(BaseModel):
    site: str
    browser: str = ""
    domain: str = ""
    cookie: str = ""


def create_app(config: Config | None = None) -> FastAPI:
    cfg = config or Config()
    APP_DIR.mkdir(parents=True, exist_ok=True)
    db = Database(APP_DIR / "vidc.db")
    manager = TaskManager(cfg, db)
    cookies = CookieStore(cfg)
    library = Library(cfg, db)
    thumb_dir = APP_DIR / "thumbs"

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        manager.start()
        try:
            yield
        finally:
            manager.stop()

    app = FastAPI(title="vidc", version=__version__, lifespan=lifespan)
    app.state.cfg = cfg
    app.state.db = db
    app.state.manager = manager
    app.state.cookies = cookies

    # ------------------------------------------------------------------ meta
    @app.get("/api/health")
    def health():
        return {"ok": True, "version": __version__, "stats": manager.stats()}

    @app.get("/api/settings")
    def get_settings():
        return cfg.as_dict()

    @app.put("/api/settings")
    def put_settings(patch: dict):
        try:
            cfg.update(patch)
        except Exception as exc:
            raise HTTPException(400, f"保存设置失败: {exc}") from exc
        return cfg.as_dict()

    @app.get("/api/doctor")
    def doctor():
        return {"checks": run_checks(cfg)}

    @app.get("/api/adapters")
    def adapters_list():
        return {"adapters": adapters.list_adapters()}

    # --------------------------------------------------------------- resolve
    @app.post("/api/resolve")
    def resolve(body: ResolveRequest):
        try:
            return resolve_url(body.url, cfg, playlist=body.playlist)
        except ResolveError as exc:
            raise HTTPException(400, str(exc)) from exc

    # ----------------------------------------------------------------- tasks
    @app.get("/api/tasks")
    def list_tasks(status: str | None = None, limit: int = 500):
        rows = db.list_tasks(status, limit=limit)
        return {"tasks": public_tasks(db, rows), "stats": manager.stats()}

    @app.post("/api/tasks")
    def create_tasks(body: TaskCreate):
        urls = body.urls
        if isinstance(urls, str):
            urls = urls.splitlines()
        urls = [u.strip() for u in urls if u and u.strip()]
        if not urls:
            raise HTTPException(400, "请至少提供一个链接")
        if len(urls) > 200:
            raise HTTPException(400, "一次最多提交 200 个链接")
        results = manager.add_tasks(
            urls,
            fmt=body.format,
            audio_only=body.audio_only,
            container=body.container,
            subs=body.subs,
            output_dir=body.dir,
            expand_playlist=body.expand_playlist,
            http_headers=body.headers,
            force=body.force or bool(body.headers),
        )
        ok = sum(1 for r in results if r.get("ok"))
        return {"results": results, "created": ok, "total": len(results)}

    @app.get("/api/tasks/{task_id}")
    def get_task(task_id: str):
        task = db.get_task(task_id)
        if not task:
            raise HTTPException(404, "任务不存在")
        return public_tasks(db, [task])[0]

    @app.post("/api/tasks/{task_id}/pause")
    def task_pause(task_id: str):
        if not db.get_task(task_id):
            raise HTTPException(404, "任务不存在")
        return {"ok": manager.pause(task_id)}

    @app.post("/api/tasks/{task_id}/resume")
    def task_resume(task_id: str):
        if not db.get_task(task_id):
            raise HTTPException(404, "任务不存在")
        return {"ok": manager.resume(task_id)}

    @app.post("/api/tasks/{task_id}/retry")
    def task_retry(task_id: str):
        if not db.get_task(task_id):
            raise HTTPException(404, "任务不存在")
        return {"ok": manager.retry(task_id)}

    @app.post("/api/tasks/{task_id}/cancel")
    def task_cancel(task_id: str):
        if not db.get_task(task_id):
            raise HTTPException(404, "任务不存在")
        return {"ok": manager.cancel(task_id)}

    @app.post("/api/tasks/{task_id}/open")
    def task_open(task_id: str, reveal: bool = False):
        task = db.get_task(task_id)
        if not task:
            raise HTTPException(404, "任务不存在")
        path = Path(task.get("output_path") or "")
        if not path.is_file():
            raise HTTPException(404, "文件不存在，可能已被移动或删除")
        try:
            open_path(path, reveal=reveal)
        except FileNotFoundError as exc:
            raise HTTPException(404, "文件不存在") from exc
        return {"ok": True}

    @app.delete("/api/tasks/{task_id}")
    def delete_task(task_id: str, delete_file: bool = False):
        if not manager.delete(task_id, delete_file=delete_file):
            raise HTTPException(404, "任务不存在")
        return {"ok": True}

    @app.post("/api/bulk/{action}")
    def bulk_action(action: str):
        if action == "pause_all":
            return {"affected": manager.pause_all()}
        if action == "resume_all":
            return {"affected": manager.resume_all()}
        if action == "retry_failed":
            return {"affected": manager.retry_failed()}
        if action == "clear_completed":
            return {"affected": manager.clear_completed()}
        raise HTTPException(404, f"未知操作: {action}")

    # ------------------------------------------------------------------- SSE
    @app.get("/api/events")
    async def events(request: Request):
        async def stream():
            while True:
                if await request.is_disconnected():
                    break
                data = await asyncio.to_thread(manager.snapshot)
                yield f"data: {json.dumps(data, ensure_ascii=False)}\n\n"
                await asyncio.sleep(1)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # ---------------------------------------------------------------- sniff
    @app.post("/api/sniff")
    async def run_sniff(body: SniffRequest):
        url = body.url.strip()
        if not url.startswith(("http://", "https://")):
            raise HTTPException(400, "请输入 http/https 链接")
        site = guess_site(url)
        cookie_file = cookies.file_for(site or "")
        try:
            results = await sniff(
                url, wait=body.wait, headers=body.headers, cookie_file=cookie_file
            )
        except SniffError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"url": url, "results": results}

    # -------------------------------------------------------------- library
    @app.get("/api/library")
    def library_list(q: str = "", site: str = "", limit: int = 300, kind: str = ""):
        items = library.search(q, site, limit=limit, kind=kind)
        video_root = cfg.download_dir
        music_root = cfg.music_dir
        for item in items:
            path = Path(item["path"])
            item["playable"] = path.suffix.lower() in BROWSER_PLAYABLE
            roots = (music_root, video_root) if item.get("kind") == "music" else (video_root, music_root)
            item["dir"] = path.parent.name
            for root in roots:
                try:
                    rel = path.parent.resolve().relative_to(root)
                    item["dir"] = "" if str(rel) == "." else rel.as_posix()
                    break
                except (ValueError, OSError):
                    continue
        return {
            "items": items,
            "sites": library.sites(kind),
            "stats": library.stats(),
        }

    @app.post("/api/library/rebuild")
    def library_rebuild():
        return library.rebuild()

    @app.get("/api/library/{media_id}")
    def library_item(media_id: int):
        item = library.get(media_id)
        if not item:
            raise HTTPException(404, "媒体不存在")
        path = Path(item["path"])
        item["exists"] = path.exists()
        item["playable"] = path.suffix.lower() in BROWSER_PLAYABLE
        video_root = cfg.download_dir
        music_root = cfg.music_dir
        roots = (music_root, video_root) if item.get("kind") == "music" else (video_root, music_root)
        item["dir"] = path.parent.name
        for root in roots:
            try:
                rel = path.parent.resolve().relative_to(root)
                item["dir"] = "" if str(rel) == "." else rel.as_posix()
                break
            except (ValueError, OSError):
                continue
        return item

    @app.post("/api/library/{media_id}/open")
    def library_open(media_id: int, reveal: bool = False):
        item = library.get(media_id)
        if not item:
            raise HTTPException(404, "媒体不存在")
        try:
            open_path(Path(item["path"]), reveal=reveal)
        except FileNotFoundError as exc:
            raise HTTPException(404, "文件已被移动或删除") from exc
        return {"ok": True}

    @app.get("/api/library/{media_id}/stream")
    def library_stream(media_id: int, request: Request):
        item = library.get(media_id)
        if not item:
            raise HTTPException(404, "媒体不存在")
        path = Path(item["path"])
        if not path.is_file():
            raise HTTPException(404, "文件已被移动或删除")
        size = path.stat().st_size
        if size <= 0:
            raise HTTPException(416, "文件为空")
        media_type = _media_mime(path)
        headers = {"Accept-Ranges": "bytes", "Cache-Control": "no-store"}
        range_header = (request.headers.get("range") or "").strip()

        if not range_header:
            headers["Content-Length"] = str(size)
            return StreamingResponse(
                _iter_range(path, 0, size), media_type=media_type, headers=headers
            )

        match = _parse_range(range_header, size)
        if not match:
            raise HTTPException(
                416, "Range 无效或超出文件范围", headers={**headers, "Content-Range": f"bytes */{size}"}
            )
        start, end = match
        length = end - start + 1
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        headers["Content-Length"] = str(length)
        return StreamingResponse(
            _iter_range(path, start, length),
            status_code=206,
            media_type=media_type,
            headers=headers,
        )

    @app.get("/api/library/{media_id}/thumbnail")
    def library_thumbnail(media_id: int):
        item = library.get(media_id)
        if not item:
            raise HTTPException(404, "媒体不存在")
        cover = cover_path(item, thumb_dir, cfg)
        if not cover:
            raise HTTPException(404, "没有可用封面")
        return FileResponse(
            cover,
            media_type=image_mime(cover),
            headers={"Cache-Control": "public, max-age=604800"},
        )

    @app.get("/api/library/{media_id}/lyrics")
    def library_lyrics(media_id: int):
        item = library.get(media_id)
        if not item:
            raise HTTPException(404, "媒体不存在")
        path = Path(item["path"])
        return {
            "lrc": _read_sidecar(path.with_name(path.stem + ".lrc")),
            "translation": _read_sidecar(path.with_name(path.stem + ".tlyric.lrc")),
        }

    @app.post("/api/library/{media_id}/lyrics/fetch")
    def library_fetch_lyrics(media_id: int):
        item = library.get(media_id)
        if not item:
            raise HTTPException(404, "媒体不存在")
        path = Path(item["path"])
        if not path.is_file():
            raise HTTPException(400, "音频文件不存在")
        ref = _music_ref(db, item, path)
        if not ref:
            raise HTTPException(400, "这首歌没有可用的在线歌词来源")
        try:
            adapter = importlib.import_module(f"vidc.resolve.adapters.{ref['provider']}")
        except Exception as exc:
            raise HTTPException(500, f"歌词适配器加载失败：{exc}") from exc

        lyrics = adapter.fresh_lyrics(ref["id"], cfg)
        lrc = str(lyrics.get("lrc") or "").strip()
        if not lrc:
            label = _MUSIC_PROVIDERS.get(ref["provider"], "该平台")
            raise HTTPException(404, f"{label}没有提供这首歌的歌词")
        translation = str(lyrics.get("translation") or "").strip()
        try:
            path.with_name(path.stem + ".lrc").write_text(lrc + "\n", encoding="utf-8")
            if translation and translation != lrc:
                path.with_name(path.stem + ".tlyric.lrc").write_text(
                    translation + "\n", encoding="utf-8"
                )
        except OSError as exc:
            raise HTTPException(500, f"歌词写入失败：{exc}") from exc
        return {"lrc": lrc, "translation": translation or None}

    @app.post("/api/library/{media_id}/trash")
    def library_trash(media_id: int):
        item = library.get(media_id)
        if not item:
            raise HTTPException(404, "媒体不存在")
        path = Path(item["path"])
        try:
            target = move_to_trash(path)
        except TrashError as exc:
            raise HTTPException(400, str(exc)) from exc
        for suffix in (".lrc", ".tlyric.lrc"):
            sidecar = path.with_name(path.stem + suffix)
            if not sidecar.is_file():
                continue
            try:
                move_to_trash(sidecar)
            except TrashError:
                pass
        library.delete(media_id)
        clear_covers(media_id, thumb_dir)
        return {"ok": True, "trashed": str(target)}

    @app.delete("/api/library/{media_id}")
    def library_delete(media_id: int, delete_file: bool = False):
        if not library.delete(media_id, delete_file=delete_file):
            raise HTTPException(404, "媒体不存在")
        clear_covers(media_id, thumb_dir)
        return {"ok": True}

    # -------------------------------------------------------------- cookies
    @app.get("/api/cookies")
    def cookie_list():
        return {"cookies": cookies.list()}

    @app.post("/api/cookies/import")
    def cookie_import(body: CookieImport):
        site = body.site.strip().lower()
        if not site:
            raise HTTPException(400, "请填写站点名称，例如 bilibili")
        try:
            if body.cookie.strip():
                count = cookies.import_from_string(site, body.cookie, body.domain or None)
            else:
                count = cookies.import_from_browser(
                    site, body.browser or "chrome", body.domain or None
                )
        except (RuntimeError, ValueError) as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"ok": True, "count": count, "site": site}

    @app.delete("/api/cookies/{site}")
    def cookie_delete(site: str):
        if not cookies.delete(site):
            raise HTTPException(404, "没有该站点的 Cookie")
        return {"ok": True}

    # --------------------------------------------------------------- static
    @app.get("/")
    def index():
        # Stamp the asset URLs with their modification time so a browser that
        # cached an older style.css / app.js always picks up the new one.
        try:
            html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        except OSError:
            raise HTTPException(500, "页面文件缺失")
        for asset in ("style.css", "app.js"):
            path = WEB_DIR / asset
            try:
                stamp = int(path.stat().st_mtime)
            except OSError:
                continue
            html = html.replace(f"/static/{asset}", f"/static/{asset}?v={stamp}")
        return HTMLResponse(html, headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico")
    def favicon():
        icon = WEB_DIR / "favicon.ico"
        if not icon.is_file():
            return Response(status_code=204)
        return FileResponse(icon, media_type="image/x-icon", headers={"Cache-Control": "public, max-age=86400"})

    @app.get("/apple-touch-icon.png")
    def apple_touch_icon():
        icon = WEB_DIR / "apple-touch-icon.png"
        if not icon.is_file():
            return Response(status_code=204)
        return FileResponse(icon, media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})

    if WEB_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

    return app
