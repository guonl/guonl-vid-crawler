"""Library cover images.

Platform thumbnail URLs usually cannot be loaded by a browser directly (hotlink
protection, expiring signatures, mixed content). The server fetches them with a
site-appropriate Referer and caches the result; when that fails it falls back to
extracting a frame from the downloaded file with ffmpeg, so every card can show
a cover even fully offline.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import httpx

from ..config import Config
from ..tools import find_ffmpeg

MAX_BYTES = 12 * 1024 * 1024

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)

_REFERERS = {
    "bilibili": "https://www.bilibili.com/",
    "netease": "https://music.163.com/",
    "qqmusic": "https://y.qq.com/",
    "youtube": "https://www.youtube.com/",
    "douyin": "https://www.douyin.com/",
    "xiaohongshu": "https://www.xiaohongshu.com/",
    "weibo": "https://weibo.com/",
    "kuaishou": "https://www.kuaishou.com/",
    "twitter": "https://x.com/",
    "instagram": "https://www.instagram.com/",
    "vimeo": "https://vimeo.com/",
}


def cover_path(item: dict, cache_dir: Path, config: Config | None = None) -> Path | None:
    """Return a usable cover for a library item, creating it when necessary."""
    try:
        media_id = int(item.get("id") or 0)
    except (TypeError, ValueError):
        return None
    if media_id <= 0:
        return None

    cache_dir = Path(cache_dir)
    size = int(item.get("size") or 0)
    target = cache_dir / f"{media_id}-{size}.jpg"
    if target.is_file() and target.stat().st_size > 0:
        return target

    cache_dir.mkdir(parents=True, exist_ok=True)
    url = str(item.get("thumbnail") or "").strip()
    created: Path | None = None
    if url.lower().startswith(("http://", "https://")):
        created = _download(url, str(item.get("site") or ""), target)
    if created is None:
        created = _grab_frame(Path(str(item.get("path") or "")), target, item, config)

    if created is not None:
        _shrink(created, config)
        for stale in cache_dir.glob(f"{media_id}-*.jpg"):
            if stale != created:
                stale.unlink(missing_ok=True)
    return created


def clear_covers(media_id: int, cache_dir: Path) -> None:
    for stale in Path(cache_dir).glob(f"{int(media_id)}-*.jpg"):
        stale.unlink(missing_ok=True)


def image_mime(path: Path) -> str:
    try:
        with Path(path).open("rb") as fh:
            head = fh.read(16)
    except OSError:
        return "image/jpeg"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG"):
        return "image/png"
    if head.startswith(b"RIFF") and head[8:12] == b"WEBP":
        return "image/webp"
    if head.startswith(b"GIF8"):
        return "image/gif"
    if head.startswith(b"BM"):
        return "image/bmp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"avif", b"avis"):
        return "image/avif"
    return "image/jpeg"


def _shrink(path: Path, config: Config | None) -> None:
    """Downscale oversized covers; cards never need more than ~720px."""
    try:
        if path.stat().st_size <= 512 * 1024:
            return
    except OSError:
        return
    cfg = config or Config()
    ffmpeg = find_ffmpeg(str(cfg.get("tools.ffmpeg") or ""))
    if not ffmpeg:
        return
    tmp = path.with_name(path.stem + ".small.jpg")
    command = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(path), "-frames:v", "1",
        "-vf", "scale=min(720\\,iw):-2", "-q:v", "4", str(tmp),
    ]
    try:
        subprocess.run(command, timeout=30, check=False, capture_output=True)
        if tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(path)
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        tmp.unlink(missing_ok=True)


def _download(url: str, site: str, target: Path) -> Path | None:
    headers = {"User-Agent": _UA, "Accept": "image/avif,image/webp,image/*,*/*;q=0.8"}
    referer = _referer_for(site)
    if referer:
        headers["Referer"] = referer
    tmp = target.with_suffix(".part.jpg")
    try:
        with httpx.Client(follow_redirects=True, timeout=10.0) as client:
            with client.stream("GET", url, headers=headers) as response:
                if response.status_code != 200:
                    return None
                ctype = (response.headers.get("content-type") or "").lower()
                if ctype and not ctype.startswith("image/"):
                    return None
                written = 0
                with tmp.open("wb") as fh:
                    for chunk in response.iter_bytes(64 * 1024):
                        written += len(chunk)
                        if written > MAX_BYTES:
                            raise ValueError("cover too large")
                        fh.write(chunk)
        if written == 0:
            return None
        tmp.replace(target)
        return target
    except (httpx.HTTPError, OSError, ValueError):
        tmp.unlink(missing_ok=True)
        return None


def _referer_for(site: str) -> str:
    lowered = site.lower()
    for key, referer in _REFERERS.items():
        if key in lowered:
            return referer
    return ""


def _grab_frame(
    path: Path, target: Path, item: dict, config: Config | None = None
) -> Path | None:
    if not path.is_file():
        return None
    cfg = config or Config()
    ffmpeg = find_ffmpeg(str(cfg.get("tools.ffmpeg") or ""))
    if not ffmpeg:
        return None

    duration = float(item.get("duration") or 0)
    offsets = ["2", "0"]
    if duration and duration < 2.5:
        offsets = ["0.5", "0"]

    tmp = target.with_suffix(".part.jpg")
    for offset in offsets:
        command = [
            ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", offset, "-i", str(path),
            "-frames:v", "1", "-vf", "scale=640:-2", "-q:v", "4",
            str(tmp),
        ]
        try:
            subprocess.run(command, timeout=30, check=False, capture_output=True)
        except (OSError, subprocess.SubprocessError):
            return None
        if tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(target)
            return target
        tmp.unlink(missing_ok=True)
    return None
