from __future__ import annotations

import importlib.util
import socket
import sys
from pathlib import Path

from .config import Config
from .tools import find_ffmpeg, find_ffprobe, ffmpeg_version


def _version(package: str) -> str:
    try:
        from importlib.metadata import version

        return version(package)
    except Exception:
        return ""


def run_checks(config: Config) -> list[dict]:
    checks: list[dict] = []

    checks.append({
        "name": "Python",
        "ok": sys.version_info >= (3, 10),
        "detail": sys.version.split()[0],
        "hint": "需要 Python 3.10 或更高版本",
    })

    ytdlp_version = _version("yt-dlp")
    checks.append({
        "name": "yt-dlp",
        "ok": bool(ytdlp_version),
        "detail": ytdlp_version or "未安装",
        "hint": "运行 pip install -U yt-dlp 安装或升级",
    })

    ffmpeg = find_ffmpeg(str(config.get("tools.ffmpeg", "")))
    checks.append({
        "name": "ffmpeg",
        "ok": bool(ffmpeg),
        "detail": ffmpeg_version(ffmpeg) if ffmpeg else "未找到",
        "hint": "音视频合并和转码需要 ffmpeg：brew install ffmpeg",
    })

    ffprobe = find_ffprobe()
    checks.append({
        "name": "ffprobe",
        "ok": bool(ffprobe),
        "detail": ffprobe or "未找到（时长校验将使用 ffmpeg 兜底）",
        "hint": "随 ffmpeg 一起安装即可",
    })

    playwright_ok = importlib.util.find_spec("playwright") is not None
    browser_ok = False
    if playwright_ok:
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as p:
                path = p.chromium.executable_path
                browser_ok = bool(path and Path(path).exists())
        except Exception:
            browser_ok = False
    checks.append({
        "name": "嗅探器 Playwright",
        "ok": playwright_ok and browser_ok,
        "detail": (
            "已就绪" if playwright_ok and browser_ok
            else ("已安装，但 Chromium 未下载" if playwright_ok else "未安装（嗅探功能不可用）")
        ),
        "hint": "pip install playwright && python -m playwright install chromium",
    })

    checks.append({
        "name": "浏览器 Cookie 读取",
        "ok": importlib.util.find_spec("browser_cookie3") is not None,
        "detail": "browser-cookie3 " + _version("browser_cookie3"),
        "hint": "pip install browser-cookie3",
    })

    download_dir = config.download_dir
    writable = False
    try:
        download_dir.mkdir(parents=True, exist_ok=True)
        probe = download_dir / ".vidc_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        writable = True
    except OSError:
        writable = False
    checks.append({
        "name": "下载目录",
        "ok": writable,
        "detail": str(download_dir),
        "hint": "目录不可写，请在设置中更换下载目录",
    })

    music_dir = config.music_dir
    music_writable = False
    try:
        music_dir.mkdir(parents=True, exist_ok=True)
        probe = music_dir / ".vidc_write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        music_writable = True
    except OSError:
        music_writable = False
    checks.append({
        "name": "音乐目录",
        "ok": music_writable,
        "detail": str(music_dir),
        "hint": "目录不可写，请在设置中更换音乐目录",
    })

    host, port = config.server_host, config.server_port
    port_free = True
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
    except OSError:
        # port may be held by our own running server, that is fine
        port_free = False
    checks.append({
        "name": "服务端口",
        "ok": True,
        "detail": f"{host}:{port} " + ("已被占用（可能是 vidc 自身）" if not port_free else "可用"),
        "hint": "如被其他程序占用，可在设置中更换端口",
    })

    return checks
