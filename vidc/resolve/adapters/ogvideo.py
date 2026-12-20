"""Fallback adapter: extract a video source from any page's Open Graph / HTML5 tags.

This adapter claims every URL ("*") but is only consulted after yt-dlp fails,
so it acts as a safety net for ordinary blog / news pages.
"""

from __future__ import annotations

import html
import json
import re
from urllib.parse import urljoin

import httpx

from ...config import Config
from ...models import Format, MediaInfo
from ...util import human_size

DOMAINS = ["*"]

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)

_VIDEO_EXT = re.compile(r"\.(mp4|webm|m3u8|mpd|flv|mov)(\?|$)", re.I)
_META = re.compile(r"<meta\s+[^>]*>", re.I | re.S)
_ATTR = re.compile(r'([\w:-]+)\s*=\s*["\']([^"\']*)["\']', re.S)
_SOURCE = re.compile(r"<(?:video|source)\b[^>]*>", re.I | re.S)
_LDJSON = re.compile(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', re.I | re.S)


def resolve(url: str, config: Config) -> dict | None:
    headers = {"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
    proxy = str(config.get("network.proxy", "") or "").strip() or None
    with httpx.Client(
        follow_redirects=True,
        timeout=20,
        headers=headers,
        proxy=proxy,
    ) as client:
        resp = client.get(url)
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "")

        # direct media file
        if content_type.startswith("video/") or _VIDEO_EXT.search(url):
            return _single(url, "", url, (_header_int(resp.headers.get("content-length"))), resp.headers)

        text = resp.text
        page_title = _meta_value(text, "og:title") or _title(text) or url

        candidates: list[tuple[str, int]] = []
        for prop in ("og:video", "og:video:url", "og:video:secure_url",
                     "twitter:player:stream"):
            value = _meta_value(text, prop)
            if value:
                candidates.append((value, 0))
        for match in _SOURCE.finditer(text):
            attrs = dict(_ATTR.findall(match.group(0)))
            src = attrs.get("src") or attrs.get("data-src")
            if src and _VIDEO_EXT.search(src):
                candidates.append((src, _to_int(attrs.get("height"))))
        for match in _LDJSON.finditer(text):
            try:
                data = json.loads(html.unescape(match.group(1)))
            except ValueError:
                continue
            for item in _walk(data):
                if isinstance(item, dict) and item.get("@type") in ("VideoObject", "Clip"):
                    content_url = item.get("contentUrl")
                    if content_url:
                        candidates.append((str(content_url), 0))

        if not candidates:
            return None

        seen = set()
        formats: list[Format] = []
        title = page_title
        for raw, height in candidates:
            full = urljoin(url, raw.strip())
            if full in seen:
                continue
            seen.add(full)
            ext = full.split("?")[0].rsplit(".", 1)[-1].lower() if "." in full else ""
            formats.append(Format(id=str(len(formats) + 1), ext=ext, height=height, note="网页嗅探"))

        if not formats:
            return None

        media = MediaInfo(
            url=url,
            site="web",
            title=title,
            thumbnail=_meta_value(text, "og:image") or "",
            description=(_meta_value(text, "og:description") or "")[:400],
            formats=formats,
            meta={"webpage_url": url, "http_headers": {"Referer": url, "User-Agent": _UA}},
        )
        return media.to_dict()


def _single(url: str, title: str, referer: str, size: int, headers) -> dict:
    ext = url.split("?")[0].rsplit(".", 1)[-1].lower()
    media = MediaInfo(
        url=url,
        site="direct",
        title=title or url.rsplit("/", 1)[-1],
        formats=[Format(id="1", ext=ext, filesize=size, note=human_size(size))],
        meta={"webpage_url": referer, "http_headers": {"Referer": referer}},
    )
    return media.to_dict()


def _walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _meta_value(text: str, prop: str) -> str:
    for match in _META.finditer(text):
        attrs = dict(_ATTR.findall(match.group(0)))
        key = attrs.get("property") or attrs.get("name") or ""
        if key.lower() == prop.lower():
            return html.unescape(attrs.get("content") or "").strip()
    return ""


def _title(text: str) -> str:
    match = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    return html.unescape(match.group(1)).strip() if match else ""


def _header_int(value: str | None) -> int:
    return _to_int(value)


def _to_int(value) -> int:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return 0
