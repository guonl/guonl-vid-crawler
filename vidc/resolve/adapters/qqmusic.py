"""QQ Music adapter: song metadata, every playable quality and LRC lyrics.

The public y.qq.com pages are JS-driven, and yt-dlp's QQMusic extractor only
matches the old ``/n/ryqq/songDetail/<mid>`` path -- the newer
``/n/ryqq_v2/songDetail/<mid>`` pages fall through to the generic extractor and
fail. This adapter pulls the song mid out of any song page, asks the
``musicu.fcg`` API for the track detail and every stream vkey, and exposes the
levels the account can actually play: FLAC/APE (lossless), 320k MP3, 192k OGG,
128k MP3 and AAC fallbacks. Imported cookies (``uin`` + ``qqmusic_key``) unlock
the VIP levels, and the signed vkey URLs are refreshed right before downloading.
"""

from __future__ import annotations

import base64
import json
import random
import re
import time
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx

from ...config import Config
from ...core.cookies import CookieStore, _parse_netscape
from ...models import Format, MediaInfo
from ..ytdlp_engine import ResolveError

DOMAINS = ["y.qq.com", "i.y.qq.com", "c.y.qq.com"]

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)

_API = "https://u.y.qq.com/cgi-bin/musicu.fcg"
_STREAM_BASE = "https://dl.stream.qqmusic.qq.com/"
_COVER = "https://y.qq.com/music/photo_new/T002R300x300M000{}.jpg"

_SONG_PATH = re.compile(r"/(?:songDetail|song)/([0-9A-Za-z]{8,30})(?:\.html)?(?:$|[/?#])")
_SONG_PARAM = re.compile(r"[?&#](?:songmid|songMid|mid)=([0-9A-Za-z]{8,30})")
_LRC_TIME = re.compile(r"\[\d{1,3}:\d{1,2}(?:[.:]\d{1,3})?\]")
_DATE = re.compile(r"^(\d{4})\D?(\d{2})\D?(\d{2})")

# prefix, container, level id used by the music UI, nominal bitrate (bps)
_FORMAT_SPECS = [
    ("F000", "flac", "lossless", 0),
    ("A000", "ape", "lossless", 0),
    ("M800", "mp3", "exhigh", 320_000),
    ("O600", "ogg", "higher", 192_000),
    ("M500", "mp3", "standard", 128_000),
    ("C400", "m4a", "standard", 96_000),
    ("C200", "m4a", "standard", 48_000),
]
_FORMAT_BY_PREFIX = {spec[0]: spec for spec in _FORMAT_SPECS}
_SIZE_KEYS = {
    "F000": "size_flac",
    "A000": "size_ape",
    "M800": "size_320mp3",
    "O600": "size_192ogg",
    "M500": "size_128mp3",
    "C400": "size_96aac",
    "C200": "size_48aac",
}
_NOTES = {
    "F000": "无损 FLAC",
    "A000": "无损 APE",
    "M800": "320k MP3",
    "O600": "192k OGG",
    "M500": "128k MP3",
    "C400": "96k AAC",
    "C200": "48k AAC",
}


def matches_url(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if not (host == "y.qq.com" or host.endswith(".y.qq.com")):
        return False
    return song_mid_from_url(url) is not None


def song_mid_from_url(url: str) -> str | None:
    if not url:
        return None
    match = _SONG_PATH.search(urlparse(url).path)
    if not match:
        match = _SONG_PARAM.search(url)
    return match.group(1) if match else None


def canonical_url(song_mid: str) -> str:
    return f"https://y.qq.com/n/ryqq/songDetail/{song_mid}"


def resolve(url: str, config: Config) -> dict:
    song_mid = song_mid_from_url(url)
    if not song_mid:
        raise ResolveError(
            "暂不支持这个 QQ 音乐页面。目前支持单曲链接，例如：\n"
            "https://y.qq.com/n/ryqq/songDetail/001HNiTl2PL9SL"
        )
    cookie_header, uin = _cookie(config)
    try:
        with _client(config, cookie_header) as client:
            detail = _song_detail(client, song_mid, uin)
            if not detail:
                raise ResolveError(
                    "QQ 音乐歌曲信息获取失败：歌曲不存在，或接口暂时不可用"
                )
            variants, lyrics = _fetch_streams(
                client, song_mid, detail, uin, with_lyrics=True
            )
    except ResolveError:
        raise
    except Exception as exc:
        raise ResolveError(
            f"QQ 音乐接口请求失败：{type(exc).__name__}: {exc}"
        ) from exc
    if not variants:
        if not cookie_header:
            raise ResolveError(
                "没有拿到可播放的地址：这首歌可能需要会员 / 购买，或已下架。\n"
                "到「设置 → Cookie 管理」，站点名称填 qqmusic，粘贴包含 uin 和 "
                "qqmusic_key 的 Cookie（或从浏览器读取），再重新解析。"
            )
        raise ResolveError(
            "没有拿到可播放的地址：当前账号没有这首歌的播放权限（会员 / 付费歌曲），"
            "或 Cookie 已过期。\n"
            "可以在「设置 → Cookie 管理」重新导入 QQ 音乐 Cookie 后再试。"
        )
    return _build_media(url, song_mid, detail, variants, lyrics)


def fresh_variants(song_mid: str, config: Config) -> list[dict]:
    """Fetch the current playable stream list right before downloading."""
    if not song_mid:
        return []
    try:
        cookie_header, uin = _cookie(config)
        with _client(config, cookie_header) as client:
            detail = _song_detail(client, song_mid, uin)
            if not detail:
                return []
            variants, _ = _fetch_streams(client, song_mid, detail, uin)
            return variants
    except Exception:
        return []


def fresh_variant(song_mid: str, level: str, config: Config) -> dict | None:
    """Fetch a fresh signed stream URL right before downloading (vkeys expire)."""
    if not level:
        return None
    for item in fresh_variants(song_mid, config):
        if item["level"] == level:
            return item
    return None


def fresh_lyrics(song_mid: str, config: Config) -> dict:
    """Fetch lyrics again right before saving (older tasks or transient failures)."""
    if not song_mid:
        return {}
    try:
        cookie_header, uin = _cookie(config)
        with _client(config, cookie_header) as client:
            payload = _fcg(client, {
                "req_2": {
                    "module": "music.musichallSong.PlayLyricInfo",
                    "method": "GetPlayLyricInfo",
                    "param": {"songMID": song_mid},
                },
            }, uin)
    except Exception:
        return {}
    return _lyrics_from(payload)


def _build_media(
    url: str, song_mid: str, detail: dict, variants: list[dict],
    lyrics: dict | None = None,
) -> dict:
    title = str(detail.get("title") or "").strip() or f"QQ 音乐 {song_mid}"
    artists = [
        str(item.get("name") or "").strip()
        for item in (detail.get("singer") or [])
        if isinstance(item, dict) and item.get("name")
    ]
    uploader = " / ".join(artists)
    album_obj = detail.get("album") or {}
    album = str(album_obj.get("title") or album_obj.get("name") or "").strip()
    duration = float(detail.get("interval") or 0)
    cover = _cover_url(album_obj)
    upload_date = ""
    match = _DATE.match(str(detail.get("time_public") or album_obj.get("time_public") or ""))
    if match:
        upload_date = "".join(match.groups())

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
            note=item.get("note") or "",
        )
        for item in variants
    ]

    description = "QQ 音乐 · 可选择音质"
    if album:
        description = f"专辑：{album} · {description}"

    meta = {
        "http_headers": {
            "Referer": "https://y.qq.com/",
            "User-Agent": _UA,
        },
        "music": {
            "provider": "qqmusic",
            "id": song_mid,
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
        "webpage_url": canonical_url(song_mid),
    }

    media = MediaInfo(
        url=canonical_url(song_mid),
        site="QQMusic",
        title=title,
        uploader=uploader,
        duration=duration,
        thumbnail=cover,
        description=description,
        formats=formats,
        meta=meta,
    )
    return media.to_dict()


def _cover_url(album_obj: dict) -> str:
    key = str(album_obj.get("pmid") or album_obj.get("mid") or "").strip()
    return _COVER.format(key) if key else ""


def _cookie(config: Config) -> tuple[str, str]:
    """Return (Cookie header, numeric QQ uin) from the imported cookie file.

    Only the site-specific ``qqmusic.txt`` is used here; the generic default
    cookie file belongs to whatever site the user imported last.
    """
    path = CookieStore(config).path_for("qqmusic")
    try:
        text = Path(path).read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return "", "0"
    cookies = [
        cookie for cookie in _parse_netscape(text)
        if "qq.com" in (cookie.get("domain") or "") and cookie.get("name")
    ]
    header = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    uin = "0"
    for name in ("uin", "wxuin", "p_uin"):
        for cookie in cookies:
            if cookie["name"].lower() != name:
                continue
            digits = re.sub(r"\D", "", cookie.get("value") or "")
            if digits:
                uin = digits
                break
        if uin != "0":
            break
    return header, uin


def _client(config: Config, cookie_header: str) -> httpx.Client:
    headers = {
        "User-Agent": _UA,
        "Referer": "https://y.qq.com/",
        "Content-Type": "application/json",
    }
    if cookie_header:
        headers["Cookie"] = cookie_header
    proxy = str(config.get("network.proxy", "") or "").strip() or None
    return httpx.Client(
        headers=headers,
        timeout=int(config.get("network.timeout", 30) or 30),
        follow_redirects=True,
        proxy=proxy,
    )


def _fcg(client: httpx.Client, request: dict, uin: str) -> dict:
    body = {
        "comm": {"cv": 0, "ct": 24, "format": "json", "uin": int(uin or 0)},
        **request,
    }
    resp = client.post(
        _API,
        content=json.dumps(body, ensure_ascii=False, separators=(",", ":")),
    )
    resp.raise_for_status()
    payload = resp.json()
    return payload if isinstance(payload, dict) else {}


def _song_detail(client: httpx.Client, song_mid: str, uin: str) -> dict | None:
    payload = _fcg(client, {
        "info": {
            "module": "music.pf_song_detail_svr",
            "method": "get_song_detail_yqq",
            "param": {"song_mid": song_mid, "song_type": 0},
        },
    }, uin)
    data = (payload.get("info") or {}).get("data") or {}
    track = data.get("track_info")
    if isinstance(track, dict) and track.get("mid"):
        return track
    return None


def _fetch_streams(
    client: httpx.Client, song_mid: str, detail: dict, uin: str,
    with_lyrics: bool = False,
) -> tuple[list[dict], dict]:
    media_mid = str((detail.get("file") or {}).get("media_mid") or "").strip()
    if not media_mid:
        return [], {}
    request: dict = {
        "req_1": {
            "module": "vkey.GetVkeyServer",
            "method": "CgiGetVkey",
            "param": {
                "guid": _guid(),
                "songmid": [song_mid] * len(_FORMAT_SPECS),
                "songtype": [0] * len(_FORMAT_SPECS),
                "uin": str(uin or "0"),
                "loginflag": 1,
                "platform": "20",
                "filename": [
                    f"{prefix}{media_mid}.{ext}"
                    for prefix, ext, _level, _abr in _FORMAT_SPECS
                ],
            },
        },
    }
    if with_lyrics:
        request["req_2"] = {
            "module": "music.musichallSong.PlayLyricInfo",
            "method": "GetPlayLyricInfo",
            "param": {"songMID": song_mid},
        }
    payload = _fcg(client, request, uin)
    variants = _variants_from(payload, detail)
    lyrics = _lyrics_from(payload) if with_lyrics else {}
    return variants, lyrics


def _variants_from(payload: dict, detail: dict) -> list[dict]:
    items = ((payload.get("req_1") or {}).get("data") or {}).get("midurlinfo") or []
    available: dict[str, str] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        prefix = str(item.get("filename") or "")[:4]
        purl = str(item.get("purl") or "").strip()
        if prefix in _FORMAT_BY_PREFIX and purl:
            available[prefix] = purl
    if not available:
        return []

    chosen: list[str] = []
    if "F000" in available:
        chosen.append("F000")
    elif "A000" in available:
        chosen.append("A000")
    for prefix in ("M800", "O600", "M500"):
        if prefix in available:
            chosen.append(prefix)
    if not any(prefix.startswith("M") or prefix == "O600" for prefix in chosen):
        # AAC is only a fallback when no MP3/OGG stream is playable.
        for prefix in ("C400", "C200"):
            if prefix in available:
                chosen.append(prefix)
                break

    duration = int(detail.get("interval") or 0)
    files = detail.get("file") or {}
    variants = []
    for prefix in chosen:
        _prefix, ext, level, nominal = _FORMAT_BY_PREFIX[prefix]
        size = int(files.get(_SIZE_KEYS[prefix]) or 0)
        br = nominal or (int(size * 8 / duration) if size and duration else 0)
        variants.append({
            "level": level,
            "ext": ext,
            "br": br,
            "size": size,
            "url": _stream_url(available[prefix]),
            "note": _NOTES[prefix],
        })
    return variants


def _stream_url(purl: str) -> str:
    return purl if purl.lower().startswith(("http://", "https://")) else urljoin(
        _STREAM_BASE, purl.lstrip("/")
    )


def _lyrics_from(payload: dict) -> dict:
    block = payload.get("req_2") or {}
    if block.get("code") not in (0, None):
        return {}
    data = block.get("data") or {}
    lrc = _lrc(_decode(data.get("lyric")))
    if not lrc:
        return {}
    result = {"lrc": lrc}
    translation = _lrc(_decode(data.get("trans")))
    if translation and translation != lrc:
        result["translation"] = translation
    return result


def _decode(value) -> str:
    if not value:
        return ""
    try:
        raw = base64.b64decode(str(value))
    except (ValueError, TypeError):
        return ""
    try:
        return raw.decode("utf-8").strip("﻿ \r\n")
    except UnicodeDecodeError:
        return ""


def _lrc(text: str) -> str:
    """QQ sometimes returns plain text or QRC; only keep timestamped LRC."""
    return text if text and _LRC_TIME.search(text) else ""


def _guid() -> str:
    cur_ms = int(time.time() * 1000) % 1000
    return str(int(round(random.random() * 2147483647) * cur_ms % 1e10))
