from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

MEDIA_EXTS = {
    ".mp4", ".mkv", ".webm", ".mov", ".avi", ".flv", ".ts", ".m4v",
    ".mp3", ".m4a", ".aac", ".flac", ".wav", ".opus", ".ogg",
}
AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".opus", ".ogg"}
SIDECAR_EXTS = {".srt", ".vtt", ".ass", ".ssa", ".json", ".lrc", ".jpg", ".jpeg", ".png", ".webp"}

_INVALID_FS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_WS = re.compile(r"\s+")
_RESERVED = {
    "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def now() -> float:
    return time.time()


def human_size(num: float | int | None) -> str:
    if not num:
        return "0 B"
    num = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(num) < 1024 or unit == "TB":
            return f"{num:.1f} {unit}" if unit != "B" else f"{int(num)} B"
        num /= 1024
    return f"{num:.1f} TB"


def human_duration(seconds: float | int | None) -> str:
    if not seconds or seconds < 0:
        return "--:--"
    seconds = int(seconds)
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes}:{secs:02d}"


def human_eta(seconds: float | int | None) -> str:
    if seconds is None or seconds < 0:
        return "--"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m{secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"


def sanitize_component(value: str, maxlen: int = 120, max_bytes: int = 0) -> str:
    value = _INVALID_FS.sub("_", str(value or ""))
    value = _WS.sub(" ", value).strip().strip(".")
    if not value:
        value = "untitled"
    if value.upper() in _RESERVED:
        value = f"_{value}"
    if len(value) > maxlen:
        value = value[:maxlen].rstrip(" .")
    if max_bytes and len(value.encode("utf-8")) > max_bytes:
        value = value.encode("utf-8")[:max_bytes].decode("utf-8", "ignore").rstrip(" .")
    return value or "untitled"


def json_loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


def json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def unique_path(path: Path) -> Path:
    """Return a non-existing path by appending ' (n)'."""
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    for index in range(2, 10000):
        candidate = path.with_name(f"{stem} ({index}){suffix}")
        if not candidate.exists():
            return candidate
    return path.with_name(f"{stem} ({int(time.time())}){suffix}")


def is_media_file(path: Path) -> bool:
    return path.suffix.lower() in MEDIA_EXTS


def fmt_upload_date(raw: Any) -> str:
    text = str(raw or "").strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    return time.strftime("%Y-%m-%d")


def classify_error(message: str) -> str:
    low = (message or "").lower()
    login_hints = (
        "sign in", "log in", "login", "private video", "会员", "premium",
        "cookies", "account", "subscription", "需要登录", "请先登录", "登录",
    )
    if any(h in low for h in login_hints):
        return "NEED_LOGIN"
    return "FAILED"


def is_retryable(message: str) -> bool:
    low = (message or "").lower()
    fatal = (
        "unsupported url", "private video", "not available", "removed",
        "drm", "copyright", "sign in", "login", "会员", "404",
        "is not a valid url", "no video formats",
    )
    if any(h in low for h in fatal):
        return False
    transient = (
        "timed out", "timeout", "connection", "temporary failure", "network",
        "http error 5", "429", "too many requests", "unable to download",
        "fragment", "reset by peer", "eof occurred",
    )
    return any(h in low for h in transient)
