from __future__ import annotations

from ..config import Config
from ..core.cookies import CookieStore
from . import adapters
from .adapters import netease, qqmusic
from .ytdlp_engine import ResolveError, YouTubeLoginRequired, resolve as resolve_ytdlp


def resolve_url(
    url: str,
    config: Config,
    playlist: bool = False,
    headers: dict | None = None,
) -> dict:
    """Resolve a URL through the chain: yt-dlp -> site adapters."""
    url = (url or "").strip()
    if not url:
        raise ResolveError("链接为空")
    if not url.lower().startswith(("http://", "https://")):
        raise ResolveError("不是有效的 http/https 链接")

    # Douyin share links carry the video id as ?modal_id=...; rewrite to the
    # canonical video page so both yt-dlp and the adapter can understand it.
    if "douyin.com" in url and "modal_id=" in url:
        from .adapters.douyin import canonical_url

        url = canonical_url(url)

    # Music pages are JS-driven and yt-dlp's extractors either only return a
    # short trial clip (NetEase) or miss the current song page layout (QQ
    # Music's /n/ryqq_v2 pages), so let the dedicated music adapters go first.
    if netease.matches_url(url):
        try:
            result = netease.resolve(url, config)
        except ResolveError:
            raise
        except Exception as exc:
            raise ResolveError(f"网易云音乐解析失败：{type(exc).__name__}: {exc}") from exc
        if result:
            return result

    if qqmusic.matches_url(url):
        try:
            result = qqmusic.resolve(url, config)
        except ResolveError:
            raise
        except Exception as exc:
            raise ResolveError(f"QQ 音乐解析失败：{type(exc).__name__}: {exc}") from exc
        if result:
            return result

    errors: list[str] = []
    try:
        return resolve_ytdlp(url, config, playlist=playlist, headers=headers)
    except YouTubeLoginRequired:
        raise
    except ResolveError as exc:
        errors.append(str(exc))

    # Site adapters are the fallback whenever yt-dlp cannot handle the URL.
    # They resolve a single media item even when a playlist was requested.
    result = adapters.resolve(url, config)
    if result:
        return result

    message = errors[0] if errors else "无法解析该链接"
    if "douyin.com" in url or "iesdouyin.com" in url:
        # Douyin rejects anonymous requests with a verify page for many videos.
        if CookieStore(config).file_for("douyin"):
            message += (
                "\n提示：已带上抖音 Cookie，但仍被站点拒绝，可能是 Cookie 过期或该视频仅限 App 内播放。"
                "可以在「设置 → Cookie 管理」重新导入后再试，或改用“嗅探”。"
            )
        else:
            message += (
                "\n提示：抖音的很多视频只对有登录态的请求返回播放地址，"
                "先在「设置 → Cookie 管理」导入抖音 Cookie 再重试；也可以改用“嗅探”。"
            )
    else:
        message += "\n提示：可以切换到“嗅探”模式，从网页中直接抓取视频流。"
    raise ResolveError(message)
