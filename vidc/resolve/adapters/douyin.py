"""Douyin adapter: capture the page's DASH video/audio streams with a headless browser.

Douyin's yt-dlp extractor requires fresh cookies; the web player, however,
requests signed mp4 streams (video and audio separately) that work with a
Referer header. This adapter opens the canonical video page headlessly,
captures those two URLs, and hands them to the downloader for merging.
"""

from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from ...config import Config
from ...models import Format, MediaInfo

DOMAINS = ["douyin.com", "iesdouyin.com"]

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)

_ID_RE = re.compile(r"(?:modal_id=|/video/|/note/)(\d{8,})")


def matches_url(url: str) -> bool:
    return any(domain in url for domain in DOMAINS)


def canonical_url(url: str) -> str:
    match = _ID_RE.search(url)
    if match:
        return f"https://www.douyin.com/video/{match.group(1)}"
    return url


def resolve(url: str, config: Config) -> dict | None:
    if not matches_url(url):
        return None
    canonical = canonical_url(url)
    video_id = canonical.rstrip("/").rsplit("/", 1)[-1]

    captured = _capture(canonical)
    if not captured or not captured.get("video"):
        return None

    title = (captured.get("title") or "").removesuffix(" - 抖音").strip()
    headers = {
        "Referer": "https://www.douyin.com/",
        "User-Agent": _UA,
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    dash = {
        "id": video_id,
        "video": captured["video"],
        "audio": captured.get("audio") or "",
    }
    media = MediaInfo(
        url=canonical,
        site="Douyin",
        title=title or f"抖音视频 {video_id}",
        uploader=captured.get("author") or "",
        duration=float(captured.get("duration") or 0),
        thumbnail=captured.get("poster") or "",
        description="通过网页流抓取，下载后自动合并音视频",
        formats=[Format(
            id="dash", ext="mp4", height=0, vcodec="avc1/hvc1", acodec="aac",
            note="最佳画质（自动合并）",
        )],
        meta={"dash": dash, "http_headers": headers, "webpage_url": canonical},
    )
    return media.to_dict()


def _capture(canonical: str) -> dict | None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None

    found: dict[str, str] = {}
    meta: dict = {"title": "", "duration": 0, "poster": "", "author": ""}

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent=_UA,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
                extra_http_headers={"Referer": "https://www.douyin.com/"},
            )
            page = context.new_page()

            def on_response(response):
                try:
                    link = response.url
                    if "douyinvod.com" not in link:
                        return
                    path = urlparse(link).path
                    if "media-video" in path:
                        found.setdefault("v:" + path, link)
                    elif "media-audio" in path:
                        found.setdefault("a:" + link.split("?")[0], link)
                except Exception:
                    return

            page.on("response", on_response)
            try:
                page.goto(canonical, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass
            page.wait_for_timeout(2500)
            try:
                page.evaluate(
                    "document.querySelectorAll('video').forEach(v => {"
                    "v.muted = true; v.play().catch(() => {}); })"
                )
            except Exception:
                pass
            page.wait_for_timeout(6000)

            try:
                meta = page.evaluate(
                    """() => {
                        const v = document.querySelector('video');
                        const pick = sel => document.querySelector(sel)?.innerText || '';
                        return {
                            title: document.title || '',
                            duration: v ? (v.duration || 0) : 0,
                            poster: v ? (v.poster || '') : '',
                            author: pick('[data-e2e="video-author-name"]')
                        };
                    }"""
                ) or meta
                if not meta.get("duration"):
                    # metadata sometimes arrives a little later
                    page.wait_for_timeout(3000)
                    meta.update(page.evaluate(
                        """() => {
                            const v = document.querySelector('video');
                            return {
                                duration: v ? (v.duration || 0) : 0,
                                poster: v ? (v.poster || '') : ''
                            };
                        }"""
                    ) or {})
            except Exception:
                pass
            browser.close()
    except Exception:
        return None

    video_urls = [link for key, link in found.items() if key.startswith("v:")]
    audio_urls = [link for key, link in found.items() if key.startswith("a:")]
    if not video_urls:
        return None

    meta["video"] = max(video_urls, key=_score_video)
    if audio_urls:
        meta["audio"] = max(audio_urls, key=_score_bitrate)
    return meta


def _score_video(url: str) -> tuple[int, int]:
    path = urlparse(url).path
    avc = 1 if "avc1" in path else 0
    return (avc, _score_bitrate(url))


def _score_bitrate(url: str) -> int:
    try:
        values = parse_qs(urlparse(url).query).get("br") or ["0"]
        return int(float(values[0]))
    except (TypeError, ValueError):
        return 0
