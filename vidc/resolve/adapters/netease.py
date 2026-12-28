"""NetEase Cloud Music adapter: song metadata + every quality level via the web API.

The public music.163.com pages are JS-driven, and yt-dlp's extractor only gets
a 30-second trial clip without a login session. With the imported cookie
(MUSIC_U) the player API returns signed URLs for every quality level the
account can access, from 128k mp3 up to lossless FLAC. This adapter asks for
all levels, exposes them as selectable formats and hands the chosen one to the
downloader.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

from ...config import Config
from ...core.cookies import CookieStore, _parse_netscape
from ...models import Format, MediaInfo
from ..ytdlp_engine import ResolveError

DOMAINS = ["music.163.com"]

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)

_SONG_ID = re.compile(r"[?&#]id=(\d{6,})")
_LEVELS = [
    ("lossless", "无损"),
    ("exhigh", "320k"),
    ("higher", "192k"),
    ("standard", "128k"),
]
_LEVEL_LABEL = dict(_LEVELS)


def matches_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host == "music.163.com" or host.endswith(".music.163.com")


def song_id_from_url(url: str) -> str | None:
    if not matches_url(url):
        return None
    low = url.lower()
    if "/playlist" in low or "/album" in low or "/dj" in low:
        return None
    match = _SONG_ID.search(url)
    return match.group(1) if match else None


def canonical_url(song_id: str) -> str:
    return f"https://music.163.com/#/song?id={song_id}"


def resolve(url: str, config: Config) -> dict:
    song_id = song_id_from_url(url)
    if not song_id:
        raise ResolveError(
            "暂不支持这个网易云音乐页面。目前支持单曲链接，例如：\n"
            "https://music.163.com/#/song?id=1417849873"
        )
    cookie_header = _cookie_header(config)
    with _client(config, cookie_header) as client:
        detail = _song_detail(client, song_id)
        if not detail:
            raise ResolveError("网易云音乐歌曲信息获取失败：歌曲不存在，或接口暂时不可用")
        variants, trial_seen = _play_variants(client, song_id)
        lyrics = _lyrics(client, song_id)
    if not variants:
        if trial_seen:
            raise ResolveError(
                "当前账号没有这首歌的完整播放权限（会员专享或已下架），只能拿到 30 秒试听片段，已停止下载。"
                "可以在「设置 → Cookie 管理」换一个有权限的账号重新导入 Cookie。"
            )
        if not cookie_header:
            raise ResolveError(
                "没有拿到播放地址：网易云音乐的完整歌曲需要登录 Cookie。\n"
                "到「设置 → Cookie 管理」，站点名称填 netease，粘贴包含 MUSIC_U 的 Cookie"
                "（或登录后从浏览器读取），再重新解析。"
            )
        raise ResolveError(
            "没有拿到播放地址：Cookie 可能已过期，或这首歌受版权 / 地区限制。\n"
            "可以在「设置 → Cookie 管理」重新导入网易云音乐 Cookie 后再试。"
        )
    return _build_media(url, song_id, detail, variants, lyrics)


def fresh_variant(song_id: str, level: str, config: Config) -> dict | None:
    """Fetch a fresh signed play URL right before downloading (URLs expire)."""
    if not level:
        return None
    try:
        with _client(config, _cookie_header(config)) as client:
            return _play_level(client, song_id, level)
    except Exception:
        return None


def fresh_variants(song_id: str, config: Config) -> list[dict]:
    """Fetch the current playable quality list right before downloading."""
    if not song_id:
        return []
    try:
        with _client(config, _cookie_header(config)) as client:
            variants, _trial = _play_variants(client, song_id)
        return variants
    except Exception:
        return []


def fresh_lyrics(song_id: str, config: Config) -> dict:
    """Fetch lyrics again right before saving (older tasks or transient failures)."""
    if not song_id:
        return {}
    try:
        with _client(config, _cookie_header(config)) as client:
            return _lyrics(client, song_id)
    except Exception:
        return {}


def _build_media(
    url: str, song_id: str, detail: dict, variants: list[dict],
    lyrics: dict | None = None,
) -> dict:
    title = (detail.get("name") or "").strip() or f"网易云音乐 {song_id}"
    artists = [
        str(item.get("name") or "").strip()
        for item in (detail.get("artists") or [])
        if isinstance(item, dict) and item.get("name")
    ]
    uploader = " / ".join(artists)
    album_obj = detail.get("album") or {}
    album = str(album_obj.get("name") or "").strip()
    duration_ms = float(detail.get("duration") or 0)
    duration = round(duration_ms / 1000, 3) if duration_ms else 0.0
    cover = str(album_obj.get("picUrl") or "").strip()
    publish = detail.get("publishTime") or album_obj.get("publishTime") or 0
    upload_date = ""
    if publish:
        try:
            upload_date = time.strftime("%Y%m%d", time.localtime(float(publish) / 1000))
        except (OSError, OverflowError, ValueError):
            upload_date = ""

    formats = [
        Format(
            id=item["level"],
            ext=item["ext"],
            height=0,
            width=0,
            vcodec="none",
            acodec=item["ext"],
            filesize=int(item.get("size") or 0),
            tbr=round(int(item.get("br") or 0) / 1000, 1),
            note=_format_note(item["level"], item["ext"]),
        )
        for item in variants
    ]

    description = "网易云音乐 · 可选择音质"
    if album:
        description = f"专辑：{album} · {description}"

    meta = {
        "http_headers": {
            "Referer": "https://music.163.com/",
            "User-Agent": _UA,
        },
        "music": {
            "provider": "netease",
            "id": song_id,
            "title": title,
            "artists": uploader,
            "album": album,
            "duration": duration,
            "upload_date": upload_date,
            "cover": cover,
            "lyrics": lyrics or {},
            "variants": [
                {
                    "level": item["level"],
                    "ext": item["ext"],
                    "br": item["br"],
                    "size": item["size"],
                    "url": item["url"],
                }
                for item in variants
            ],
        },
        "webpage_url": canonical_url(song_id),
    }

    media = MediaInfo(
        url=canonical_url(song_id),
        site="NeteaseMusic",
        title=title,
        uploader=uploader,
        duration=duration,
        thumbnail=cover,
        description=description,
        formats=formats,
        meta=meta,
    )
    return media.to_dict()


def _format_note(level: str, ext: str) -> str:
    suffix = "FLAC" if ext == "flac" else (ext or "mp3").upper()
    label = _LEVEL_LABEL.get(level, level)
    if level == "lossless":
        return f"无损 {suffix}" if suffix != "FLAC" else "无损 FLAC"
    return f"{label} {suffix}"


def _cookie_header(config: Config) -> str:
    cookie_file = CookieStore(config).file_for("netease")
    if not cookie_file:
        return ""
    try:
        text = Path(cookie_file).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""
    pairs = [
        f"{cookie['name']}={cookie['value']}"
        for cookie in _parse_netscape(text)
        if "163.com" in (cookie.get("domain") or "") and cookie.get("name")
    ]
    return "; ".join(pairs)


def _client(config: Config, cookie_header: str) -> httpx.Client:
    headers = {"User-Agent": _UA, "Referer": "https://music.163.com/"}
    if cookie_header:
        headers["Cookie"] = cookie_header
    proxy = str(config.get("network.proxy", "") or "").strip() or None
    return httpx.Client(
        headers=headers,
        timeout=int(config.get("network.timeout", 30) or 30),
        follow_redirects=True,
        proxy=proxy,
    )


def _song_detail(client: httpx.Client, song_id: str) -> dict | None:
    try:
        resp = client.get(
            "https://music.163.com/api/song/detail/",
            params={"id": song_id, "ids": f"[{song_id}]"},
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception:
        return None
    songs = payload.get("songs") if isinstance(payload, dict) else None
    if isinstance(songs, list) and songs and isinstance(songs[0], dict):
        return songs[0]
    return None


def _lyrics(client: httpx.Client, song_id: str) -> dict:
    """Original and translated LRC lyrics when the song has them.

    ``lv=-1`` returns the latest lyric version; some songs (e.g. newly
    uploaded ones) come back empty with ``lv=1`` even though lyrics exist, so
    fall back to ``lv=1`` when ``lv=-1`` yields nothing.
    """
    payload = _lyric_payload(client, song_id, -1, -1, -1)
    lrc = _lyric_text(payload, "lrc")
    if not lrc:
        payload = _lyric_payload(client, song_id, 1, 1, -1)
        lrc = _lyric_text(payload, "lrc")
    translation = _lyric_text(payload, "tlyric")
    result = {}
    if lrc:
        result["lrc"] = lrc
    if translation and translation != lrc:
        result["translation"] = translation
    return result


def _lyric_payload(client: httpx.Client, song_id: str, lv: int, kv: int, tv: int) -> dict:
    try:
        resp = client.get(
            "https://music.163.com/api/song/lyric",
            params={"id": song_id, "lv": lv, "kv": kv, "tv": tv},
        )
        resp.raise_for_status()
        payload = resp.json()
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _lyric_text(payload: dict, key: str) -> str:
    return str((payload.get(key) or {}).get("lyric") or "").strip()


def _play_variants(client: httpx.Client, song_id: str) -> tuple[list[dict], bool]:
    variants: list[dict] = []
    trial_seen = False
    for level, _label in _LEVELS:
        try:
            item = _play_level(client, song_id, level)
        except Exception:
            item = None
        if not item:
            continue
        if item.get("trial"):
            trial_seen = True
            continue
        variants.append(item)
    return variants, trial_seen


def _play_level(client: httpx.Client, song_id: str, level: str) -> dict | None:
    resp = client.post(
        "https://music.163.com/api/song/enhance/player/url/v1",
        data={"ids": f"[{song_id}]", "level": level, "encodeType": "mp3"},
    )
    resp.raise_for_status()
    payload = resp.json()
    data = payload.get("data") if isinstance(payload, dict) else None
    item = data[0] if isinstance(data, list) and data and isinstance(data[0], dict) else {}
    url = item.get("url")
    if not url:
        return None
    return {
        "level": level,
        "url": str(url),
        "ext": str(item.get("type") or "mp3").lower(),
        "br": int(item.get("br") or 0),
        "size": int(item.get("size") or 0),
        "trial": bool(item.get("freeTrialInfo")),
    }
