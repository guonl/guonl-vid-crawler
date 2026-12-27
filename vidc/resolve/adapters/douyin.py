"""Douyin adapter: capture the page's play URLs (with every quality) headlessly.

Douyin's yt-dlp extractor is often rejected by the site's risk control; the web
player, however, gets signed mp4 streams that work with a Referer header. This
adapter opens the canonical video page headlessly with the imported cookies,
watches the page's own `aweme/detail` response for every available definition
(1080p / 720p / 540p ...) plus the media streams the player requests, and hands
them to the downloader. The downloader picks the quality the user asked for.
"""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlparse

from ...config import Config
from ...core.cookies import CookieStore, playwright_cookies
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

    cookie_file = CookieStore(config).file_for("douyin")
    captured = _capture(canonical, cookie_file)
    if not captured or not captured.get("video"):
        return None

    detail = captured.get("detail") or {}
    variants = captured.get("variants") or []
    title = (detail.get("title") or captured.get("title") or "").removesuffix(" - 抖音").strip()
    headers = {
        "Referer": "https://www.douyin.com/",
        "User-Agent": _UA,
        "Accept-Language": "zh-CN,zh;q=0.9",
    }
    dash = {
        "id": video_id,
        "video": variants[0]["url"] if variants else captured["video"],
        "audio": captured.get("audio") or "",
    }
    if variants:
        # Each variant is a complete mp4 (video + audio); pick one at download time.
        dash["progressive"] = True
        dash["variants"] = [
            {key: item[key] for key in ("id", "height", "width", "bitrate", "size", "url")}
            for item in variants
        ]
    elif captured.get("progressive"):
        dash["progressive"] = True

    if variants:
        formats = [
            Format(
                id=item["id"], ext="mp4", height=item["height"], width=item["width"],
                vcodec="h265" if item.get("h265") else "avc1", acodec="aac",
                filesize=item.get("size") or 0,
                tbr=round((item.get("bitrate") or 0) / 1000, 1),
                note=f"{item['height']}p",
            )
            for item in variants
        ]
        description = "通过网页播放地址下载，可选择清晰度"
    else:
        formats = [Format(
            id="dash", ext="mp4", height=0, vcodec="avc1/hvc1", acodec="aac",
            note="最佳画质（自动合并）",
        )]
        description = "通过网页流抓取，下载后自动合并音视频"

    media = MediaInfo(
        url=canonical,
        site="Douyin",
        title=title or f"抖音视频 {video_id}",
        uploader=detail.get("author") or captured.get("author") or "",
        duration=float(detail.get("duration") or captured.get("duration") or 0),
        thumbnail=detail.get("poster") or captured.get("poster") or "",
        description=description,
        formats=formats,
        meta={"dash": dash, "http_headers": headers, "webpage_url": canonical},
    )
    return media.to_dict()


def _capture(canonical: str, cookie_file: str | None = None) -> dict | None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None

    found: dict[str, str] = {}
    meta: dict = {"title": "", "duration": 0, "poster": "", "author": ""}
    detail: dict = {}

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(
                user_agent=_UA,
                viewport={"width": 1280, "height": 900},
                locale="zh-CN",
                extra_http_headers={"Referer": "https://www.douyin.com/"},
            )
            if cookie_file:
                cookies = playwright_cookies(cookie_file)
                if cookies:
                    try:
                        context.add_cookies(cookies)
                    except Exception:
                        pass
            page = context.new_page()

            def on_response(response):
                try:
                    link = response.url
                    if "/aweme/v1/web/aweme/detail/" in link:
                        if not detail:
                            try:
                                payload = response.json()
                            except Exception:
                                payload = None
                            if isinstance(payload, dict) and payload.get("aweme_detail"):
                                detail.update(payload["aweme_detail"])
                        return
                    if "douyinvod.com" not in link:
                        return
                    path = urlparse(link).path
                    if "media-video" in path:
                        found.setdefault("v:" + path, link)
                    elif "media-audio" in path:
                        found.setdefault("a:" + link.split("?")[0], link)
                    elif "/video/tos/" in path:
                        # Older videos are served as one progressive mp4 with audio.
                        found.setdefault("p:" + path, link)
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
                            src: v ? (v.currentSrc || v.src || '') : '',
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
    progressive_urls = [link for key, link in found.items() if key.startswith("p:")]

    if not video_urls and not progressive_urls:
        src = meta.get("src") or ""
        if "douyinvod.com" in src:
            progressive_urls.append(src)

    if detail:
        meta["detail"] = _detail_meta(detail)
        variants = _variants_from_detail(detail)
        if variants:
            meta["variants"] = variants
            meta["video"] = variants[0]["url"]
            meta["progressive"] = True
            return meta

    if not video_urls and not progressive_urls:
        return None

    if video_urls:
        meta["video"] = max(video_urls, key=_score_video)
        meta["progressive"] = False
        if audio_urls:
            meta["audio"] = max(audio_urls, key=_score_bitrate)
    else:
        # A single mp4 that already contains both tracks.
        meta["video"] = max(progressive_urls, key=_score_bitrate)
        meta["progressive"] = True
    return meta


def _detail_meta(detail: dict) -> dict:
    video = detail.get("video") or {}
    cover = video.get("cover") or video.get("origin_cover") or {}
    covers = cover.get("url_list") or []
    author = detail.get("author") or {}
    duration = video.get("duration") or detail.get("duration") or 0
    return {
        "title": (detail.get("desc") or "").strip(),
        "author": (author.get("nickname") or "").strip(),
        "duration": float(duration) / 1000 if duration else 0,
        "poster": covers[0] if covers else "",
    }


def _variants_from_detail(detail: dict) -> list[dict]:
    """Every playable definition (1080p / 720p / 540p ...) reported by the page API."""
    video = detail.get("video") or {}
    best: dict[int, dict] = {}
    for item in video.get("bit_rate") or []:
        play = item.get("play_addr") or {}
        urls = [str(u) for u in (play.get("url_list") or []) if u]
        if not urls:
            continue
        gear = str(item.get("gear_name") or "")
        extra: dict = {}
        try:
            extra = json.loads(item.get("video_extra") or "{}")
        except (TypeError, ValueError):
            extra = {}
        height = int(play.get("height") or 0) or _height_from_text(
            extra.get("definition") or gear
        )
        if not height:
            continue
        candidate = {
            "id": gear or f"{height}p",
            "height": height,
            "width": int(play.get("width") or 0),
            "bitrate": int(item.get("bit_rate") or 0),
            "size": int(play.get("data_size") or 0),
            "h265": bool(item.get("is_h265")),
            "url": urls[0],
        }
        current = best.get(height)
        if current is None or _variant_rank(candidate) > _variant_rank(current):
            best[height] = candidate
    return sorted(best.values(), key=lambda v: (v["height"], v["bitrate"]), reverse=True)


def _variant_rank(variant: dict) -> tuple[int, int]:
    # Prefer H.264 for compatibility, then the higher bitrate.
    return (0 if variant.get("h265") else 1, variant.get("bitrate") or 0)


def _height_from_text(text: str) -> int:
    match = re.search(r"(\d{3,4})", text or "")
    return int(match.group(1)) if match else 0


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
