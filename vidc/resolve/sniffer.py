from __future__ import annotations

import re
from urllib.parse import urlparse

from ..util import human_size

MEDIA_RE = re.compile(r"\.(m3u8|mpd|mp4|webm|flv|mov|ts)(\?|$)", re.I)
STREAM_TYPES = ("mpegurl", "dash+xml", "video/", "application/octet-stream")


class SniffError(RuntimeError):
    pass


def playwright_available() -> tuple[bool, bool]:
    """Return (package_installed, browser_installed)."""
    try:
        import playwright  # noqa: F401  (availability probe)
    except ImportError:
        return False, False
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            path = p.chromium.executable_path
            import os

            return True, bool(path and os.path.exists(path))
    except Exception:
        return True, False


async def sniff(
    url: str,
    wait: float = 8,
    headers: dict | None = None,
    cookie_file: str | None = None,
) -> list[dict]:
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:  # pragma: no cover
        raise SniffError(
            "未安装 Playwright。请运行：\n"
            "  .venv/bin/pip install playwright\n"
            "  .venv/bin/python -m playwright install chromium"
        ) from exc

    found: dict[str, dict] = {}

    def on_response(response):
        try:
            resp_url = response.url
            ctype = (response.headers or {}).get("content-type", "").lower()
            length = _to_int((response.headers or {}).get("content-length"))
            if not _is_media(resp_url, ctype):
                return
            if not length and not re.search(r"\.(m3u8|mpd)(\?|$)", resp_url, re.I):
                return
            if resp_url in found:
                return
            request = response.request
            found[resp_url] = {
                "url": resp_url,
                "type": _kind(resp_url, ctype),
                "content_type": ctype.split(";")[0],
                "size": length,
                "size_text": human_size(length) if length else "",
                "referer": (request.headers or {}).get("referer", ""),
                "page_url": response.frame.url if response.frame else url,
            }
        except Exception:
            return

    async with async_playwright() as p:
        try:
            browser = await p.chromium.launch(headless=True)
        except Exception as exc:
            raise SniffError(
                "Chromium 未安装或启动失败。请运行：\n"
                "  .venv/bin/python -m playwright install chromium\n"
                f"原始错误：{exc}"
            ) from exc
        try:
            context = await browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0 Safari/537.36"
                ),
                extra_http_headers=headers or {},
                ignore_https_errors=True,
            )
            if cookie_file:
                _add_cookies(context, cookie_file)
            page = await context.new_page()
            page.on("response", on_response)
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass
            try:
                await page.wait_for_timeout(max(1.0, min(wait, 60)) * 1000)
            except Exception:
                pass
            try:
                await page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                await page.wait_for_timeout(1500)
            except Exception:
                pass
        finally:
            try:
                await context.close()
            except Exception:
                pass
            try:
                await browser.close()
            except Exception:
                pass

    results = list(found.values())
    results.sort(key=lambda item: (item["type"] != "HLS", item["type"] != "MP4", -item["size"]))
    return results


def _is_media(url: str, ctype: str) -> bool:
    if any(token in ctype for token in STREAM_TYPES):
        return True
    return bool(MEDIA_RE.search(url))


def _kind(url: str, ctype: str) -> str:
    low = url.lower()
    if ".m3u8" in low or "mpegurl" in ctype:
        return "HLS"
    if ".mpd" in low or "dash" in ctype:
        return "DASH"
    if "video/" in ctype:
        return "MP4" if "mp4" in ctype else "VIDEO"
    parsed = urlparse(url)
    ext = parsed.path.rsplit(".", 1)[-1].upper() if "." in parsed.path else ""
    return ext or "MEDIA"


def _add_cookies(context, cookie_file: str) -> None:
    cookies = []
    try:
        with open(cookie_file, encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                if not line or line.startswith("#"):
                    continue
                parts = line.rstrip("\n").split("\t")
                if len(parts) < 7:
                    continue
                cookies.append({
                    "name": parts[5],
                    "value": parts[6],
                    "domain": parts[0],
                    "path": parts[2] or "/",
                    "secure": parts[3].upper() == "TRUE",
                })
    except OSError:
        return
    if cookies:
        try:
            context.add_cookies(cookies)
        except Exception:
            pass


def _to_int(value) -> int:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return 0
