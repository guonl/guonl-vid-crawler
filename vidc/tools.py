from __future__ import annotations

import re
import shutil
import subprocess
import sys
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=1)
def _imageio_ffmpeg() -> str | None:
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def find_ffmpeg(configured: str = "") -> str | None:
    """Resolve an ffmpeg binary: explicit config > PATH > bundled imageio."""
    if configured:
        path = Path(configured).expanduser()
        if path.is_dir():
            candidate = path / "ffmpeg"
            return str(candidate) if candidate.exists() else None
        if path.exists():
            return str(path)
    found = shutil.which("ffmpeg")
    if found:
        return found
    return _imageio_ffmpeg()


def find_ffprobe() -> str | None:
    return shutil.which("ffprobe")


def ffmpeg_version(binary: str | None) -> str:
    if not binary:
        return ""
    try:
        out = subprocess.run(
            [binary, "-version"], capture_output=True, text=True, timeout=10
        )
        first = (out.stdout or "").splitlines()[0] if out.stdout else ""
        return first.replace("ffmpeg version ", "").split(" Copyright")[0].strip()
    except Exception:
        return ""


def probe_duration(path: Path) -> float | None:
    binary = find_ffprobe()
    if binary:
        try:
            out = subprocess.run(
                [
                    binary, "-v", "error", "-show_entries", "format=duration",
                    "-of", "default=noprint_wrappers=1:nokey=1", str(path),
                ],
                capture_output=True, text=True, timeout=30,
            )
            return float((out.stdout or "").strip())
        except Exception:
            pass

    # no ffprobe installed: ask ffmpeg itself for the duration header
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return None
    try:
        out = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(path)],
            capture_output=True, text=True, timeout=60,
        )
        match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", out.stderr or "")
        if match:
            hours, minutes, seconds = match.groups()
            return int(hours) * 3600 + int(minutes) * 60 + float(seconds)
    except Exception:
        return None
    return None


def open_path(path: Path, reveal: bool = False) -> None:
    """Open a file with the OS default application (or reveal it)."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(str(path))
    if sys.platform == "darwin":
        args = ["open", "-R", str(path)] if reveal else ["open", str(path)]
    elif sys.platform.startswith("win"):
        if reveal:
            args = ["explorer", "/select,", str(path)]
        else:
            import os

            os.startfile(str(path))  # type: ignore[attr-defined]
            return
    else:
        folder = path.parent if reveal else path
        args = ["xdg-open", str(folder)]
    subprocess.Popen(args)
