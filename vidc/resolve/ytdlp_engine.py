from __future__ import annotations

from urllib.parse import urlparse

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from ..config import Config
from ..models import Format, MediaInfo
from ..tools import find_ffmpeg
from ..util import human_duration
from ..core.cookies import CookieStore

DOMAIN_SITE = {
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "bilibili.com": "bilibili",
    "b23.tv": "bilibili",
    "douyin.com": "douyin",
    "iesdouyin.com": "douyin",
    "music.163.com": "netease",
    "y.qq.com": "qqmusic",
    "kuaishou.com": "kuaishou",
    "xiaohongshu.com": "xiaohongshu",
    "weibo.com": "weibo",
    "weibo.cn": "weibo",
    "x.com": "twitter",
    "twitter.com": "twitter",
    "instagram.com": "instagram",
    "tiktok.com": "tiktok",
}


class ResolveError(RuntimeError):
    pass


class YouTubeLoginRequired(ResolveError):
    pass


def youtube_login_hint(message: str) -> str:
    low = message.lower()
    if "[youtube]" in low and "sign in to confirm" in low:
        return (
            "YouTube 要求验证登录。请在浏览器中登录 YouTube，确认能播放该视频，"
            "再到「设置 → Cookie 管理」重新导入 youtube 站点的 Cookie 后重试。"
        )
    return ""


def guess_site(url: str) -> str:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return ""
    for domain, site in DOMAIN_SITE.items():
        if host == domain or host.endswith("." + domain):
            return site
    return ""


def ytdlp_runtime_options() -> dict:
    # yt-dlp only enables Deno by default. It detects installed, compatible runtimes.
    return {"js_runtimes": {"deno": {}, "node": {}}, "color": "never"}


def resolve(url: str, config: Config, playlist: bool = False, headers: dict | None = None) -> dict:
    """Resolve a URL into a normalized MediaInfo dict using yt-dlp."""
    cookie_store = CookieStore(config)
    cookies = cookie_store.file_for(guess_site(url))
    opts = {
        **ytdlp_runtime_options(),
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "socket_timeout": int(config.get("network.timeout", 30) or 30),
        "noplaylist": not playlist,
        "extract_flat": "in_playlist" if playlist else False,
        "cachedir": False,
    }
    if headers:
        opts["http_headers"] = {str(k): str(v) for k, v in headers.items() if v}
    proxy = str(config.get("network.proxy", "") or "").strip()
    if proxy:
        opts["proxy"] = proxy
    ffmpeg = find_ffmpeg(str(config.get("tools.ffmpeg", "")))
    if ffmpeg:
        opts["ffmpeg_location"] = ffmpeg
    if cookies:
        opts["cookiefile"] = cookies

    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as exc:
        hint = youtube_login_hint(str(exc))
        if hint:
            raise YouTubeLoginRequired(hint) from exc
        raise ResolveError(clean_error(str(exc))) from exc
    except Exception as exc:
        raise ResolveError(f"{type(exc).__name__}: {exc}") from exc

    if not info:
        raise ResolveError("解析结果为空，可能是不支持的链接")
    return _normalize(info, url)


def _normalize(info: dict, source_url: str) -> dict:
    entries_raw = info.get("entries")
    is_playlist = bool(entries_raw) and info.get("_type") in ("playlist", "multi_video")

    if is_playlist:
        entries = []
        for entry in entries_raw or []:
            if not entry:
                continue
            entry_url = entry.get("webpage_url") or entry.get("url") or ""
            if not str(entry_url).startswith("http"):
                continue
            entries.append({
                "url": entry_url,
                "id": str(entry.get("id") or ""),
                "title": entry.get("title") or "未命名",
                "duration": float(entry.get("duration") or 0),
                "uploader": entry.get("uploader") or info.get("uploader") or "",
                "thumbnail": _thumb(entry),
            })
        media = MediaInfo(
            url=source_url,
            site=info.get("extractor_key") or info.get("extractor") or "",
            title=info.get("title") or "播放列表",
            uploader=info.get("uploader") or info.get("channel") or "",
            thumbnail=_thumb(info),
            is_playlist=True,
            entries=entries,
            meta={"entry_count": len(entries), "webpage_url": info.get("webpage_url") or source_url},
        )
        return media.to_dict()

    formats = _formats(info)
    media = MediaInfo(
        url=info.get("webpage_url") or source_url,
        site=info.get("extractor_key") or info.get("extractor") or "",
        title=info.get("title") or "未命名视频",
        uploader=info.get("uploader") or info.get("channel") or info.get("creator") or "",
        duration=float(info.get("duration") or 0),
        thumbnail=_thumb(info),
        description=(info.get("description") or "")[:500],
        formats=formats,
        meta={
            "id": str(info.get("id") or ""),
            "upload_date": info.get("upload_date") or "",
            "webpage_url": info.get("webpage_url") or source_url,
            "duration_text": human_duration(info.get("duration")),
        },
    )
    return media.to_dict()


def _formats(info: dict) -> list[Format]:
    raw = info.get("formats") or []
    result: list[Format] = []
    seen: set[tuple] = set()
    for item in raw:
        if not item:
            continue
        note = str(item.get("format_note") or "")
        if "storyboard" in note.lower():
            continue
        height = int(item.get("height") or 0)
        vcodec = item.get("vcodec") or ""
        acodec = item.get("acodec") or ""
        if not height and not acodec:
            continue
        if item.get("ext") == "mhtml":
            continue
        key = (height, item.get("ext"), vcodec, acodec)
        if key in seen:
            continue
        seen.add(key)
        result.append(Format(
            id=str(item.get("format_id") or ""),
            ext=str(item.get("ext") or ""),
            height=height,
            width=int(item.get("width") or 0),
            vcodec=str(vcodec),
            acodec=str(acodec),
            filesize=int(item.get("filesize") or item.get("filesize_approx") or 0),
            fps=float(item.get("fps") or 0),
            tbr=float(item.get("tbr") or 0),
            note=note,
        ))
    result.sort(key=lambda f: (f.height, f.tbr, f.filesize), reverse=True)
    return result[:60]


def _thumb(info: dict) -> str:
    if info.get("thumbnail"):
        return str(info["thumbnail"])
    thumbs = info.get("thumbnails") or []
    if thumbs:
        for item in reversed(thumbs):
            if item and item.get("url"):
                return str(item["url"])
    return ""


def clean_error(message: str) -> str:
    import re

    text = re.sub(r"^\s*ERROR:\s*", "", message or "").strip()
    if "Unsupported URL" in text:
        return "不支持的链接。可以尝试“嗅探”模式抓取网页中的视频流。"
    if "Private video" in text or "login" in text.lower():
        return "该视频需要登录或没有访问权限，请先在设置中导入对应站点的 Cookie。"
    return text[:600]
