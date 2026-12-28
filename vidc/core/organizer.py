from __future__ import annotations

import shutil
from pathlib import Path

from ..config import Config
from ..util import (
    AUDIO_EXTS, MEDIA_EXTS, SIDECAR_EXTS, fmt_upload_date, sanitize_component, unique_path,
)

SITE_ALIASES = {
    "youtube": "YouTube",
    "bilibili": "Bilibili",
    "douyin": "Douyin",
    "netease": "NeteaseMusic",
    "neteasemusic": "NeteaseMusic",
    "qqmusic": "QQMusic",
    "kuaishou": "Kuaishou",
    "xiaohongshu": "Xiaohongshu",
    "weibo": "Weibo",
    "twitter": "X",
    "instagram": "Instagram",
    "tiktok": "TikTok",
}


def _first(info: dict, *keys: str, default: str = "") -> str:
    for key in keys:
        value = info.get(key)
        if value:
            return str(value)
    return default


def context_for(info: dict, ext: str = "mp4") -> dict[str, str]:
    site_raw = _first(info, "extractor_key", "extractor", "site", default="other").lower()
    site = SITE_ALIASES.get(site_raw, site_raw.title() if site_raw else "Other")
    uploader = _first(info, "uploader", "channel", "creator", "artist", default="unknown")
    title = _first(info, "title", default="untitled")
    return {
        "site": sanitize_component(site, 40, 80),
        "uploader": sanitize_component(uploader, 60, 120),
        "upload_date": fmt_upload_date(info.get("upload_date")),
        "title": sanitize_component(title, 80, 160),
        "id": sanitize_component(
            _first(info, "id") or str((info.get("meta") or {}).get("id") or "0"), 60, 80
        ),
        "ext": ext.lstrip("."),
        "playlist_title": sanitize_component(_first(info, "playlist_title", default="playlist"), 60),
        "resolution": str(info.get("height") or ""),
    }


def render_relative(info: dict, template: str, ext: str = "mp4") -> Path:
    ctx = context_for(info, ext)
    parts: list[str] = []
    for segment in str(template or "").replace("\\", "/").split("/"):
        segment = segment.strip()
        if not segment:
            continue
        try:
            rendered = segment.format_map(_SafeDict(ctx))
        except Exception:
            rendered = segment
        rendered = sanitize_component(rendered, 180, 220)
        if rendered in ("", ".", ".."):
            continue
        parts.append(rendered)
    if not parts:
        parts = [ctx["title"] or "video"]
    return Path(*parts)


class _SafeDict(dict):
    def __missing__(self, key: str) -> str:  # never crash on unknown {field}
        return ""


def is_audio_ext(ext: str) -> bool:
    return f".{str(ext or '').lstrip('.').lower()}" in AUDIO_EXTS


def _targets(config: Config, ext: str, output_dir: str = "") -> tuple[Path, str]:
    """Audio goes to the music directory/template, video to the video ones."""
    if output_dir:
        base = Path(output_dir).expanduser()
    elif is_audio_ext(ext):
        base = config.music_dir
    else:
        base = config.download_dir
    template = config.music_template if is_audio_ext(ext) else config.template
    return base, template


def preview_path(info: dict, config: Config, ext: str = "mp4") -> str:
    base, template = _targets(config, ext)
    rel = render_relative(info, template, ext)
    if rel.suffix.lower() != f".{ext.lstrip('.')}":
        rel = rel.with_name(f"{rel.name}.{ext.lstrip('.')}")
    return str(base / rel)


def place(staged: Path, info: dict, config: Config, output_dir: str = "") -> tuple[Path, bool]:
    """Move a fully downloaded file into the organized library.

    Audio files go to the music directory, video files to the video directory.
    Returns (final_path, duplicate).
    """
    ext = staged.suffix.lstrip(".").lower() or "mp4"
    base_dir, template = _targets(config, ext, output_dir)
    rel = render_relative(info, template, ext)
    if rel.suffix.lower() != f".{ext}":
        rel = rel.with_name(f"{rel.name}.{ext}")

    dest_dir = base_dir / rel.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / rel.name

    duplicate = False
    if target.exists():
        try:
            same_size = target.stat().st_size == staged.stat().st_size
        except OSError:
            same_size = False
        if same_size:
            duplicate = True
        else:
            target = unique_path(target)

    if not duplicate:
        shutil.move(str(staged), str(target))

    # move sidecars such as subtitles / thumbnails that share the stem
    _move_sidecars(staged, target)

    # clean up staging directory when empty
    try:
        parent = staged.parent
        if parent.exists() and not any(parent.iterdir()):
            parent.rmdir()
    except OSError:
        pass

    return target, duplicate


def _move_sidecars(staged: Path, target: Path) -> None:
    parent = staged.parent
    if not parent.exists():
        return
    stem = staged.stem
    for file in list(parent.iterdir()):
        if file == staged or not file.is_file():
            continue
        if file.suffix.lower() not in SIDECAR_EXTS:
            continue
        if not file.name.startswith(stem):
            continue
        suffix = file.name[len(stem):]
        if suffix.startswith(".") and len(suffix) > 1:
            side_target = target.with_name(target.stem + suffix)
            try:
                if side_target.exists():
                    side_target = unique_path(side_target)
                shutil.move(str(file), str(side_target))
            except OSError:
                pass


def pick_media_file(directory: Path) -> Path | None:
    """Pick the largest finished media file in a staging directory."""
    if not directory.exists():
        return None
    candidates = [
        p for p in directory.rglob("*")
        if p.is_file()
        and p.suffix.lower() in MEDIA_EXTS
        and not p.name.endswith(".part")
        and not p.name.endswith(".ytdl")
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda p: p.stat().st_size)


def cleanup_staging(directory: Path) -> None:
    try:
        if directory.exists():
            shutil.rmtree(directory, ignore_errors=True)
    except OSError:
        pass
