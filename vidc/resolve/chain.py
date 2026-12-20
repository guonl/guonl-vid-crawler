from __future__ import annotations

from ..config import Config
from . import adapters
from .ytdlp_engine import ResolveError, resolve as resolve_ytdlp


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

    errors: list[str] = []
    try:
        return resolve_ytdlp(url, config, playlist=playlist, headers=headers)
    except ResolveError as exc:
        errors.append(str(exc))

    # Site adapters are the fallback whenever yt-dlp cannot handle the URL.
    # They resolve a single media item even when a playlist was requested.
    result = adapters.resolve(url, config)
    if result:
        return result

    message = errors[0] if errors else "无法解析该链接"
    message += "\n提示：可以切换到“嗅探”模式，从网页中直接抓取视频流。"
    raise ResolveError(message)
