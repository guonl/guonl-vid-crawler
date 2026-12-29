from __future__ import annotations

import importlib
import re
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import httpx
from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from ..config import Config
from ..resolve.ytdlp_engine import youtube_login_hint, ytdlp_runtime_options
from ..tools import find_ffmpeg, find_ffprobe
from ..util import human_size, json_loads
from .cookies import CookieStore
from .organizer import cleanup_staging, pick_media_file

AUDIO_CODECS = {"mp3", "m4a", "aac", "flac", "wav", "opus", "ogg"}
VIDEO_CONTAINERS = {"mp4", "mkv", "webm", "mov", "flv"}


class DownloadPaused(Exception):
    pass


class DownloadCancelled(Exception):
    pass


@dataclass
class Control:
    pause: threading.Event
    cancel: threading.Event

    @classmethod
    def make(cls) -> "Control":
        return cls(pause=threading.Event(), cancel=threading.Event())


@dataclass
class DownloadResult:
    path: Path
    info: dict[str, Any]
    size: int
    warning: str = ""


class _Logger:
    """Collects yt-dlp output so failures can be explained."""

    def __init__(self, keep: int = 60):
        self.lines: list[str] = []
        self.keep = keep
        self._lock = threading.Lock()

    def _add(self, msg: str) -> None:
        with self._lock:
            for line in str(msg).splitlines():
                line = line.strip()
                if line:
                    self.lines.append(line)
            self.lines = self.lines[-self.keep:]

    def debug(self, msg: str) -> None:
        self._add(msg)

    def info(self, msg: str) -> None:
        self._add(msg)

    def warning(self, msg: str) -> None:
        self._add(msg)

    def error(self, msg: str) -> None:
        self._add(msg)

    def tail(self, count: int = 12) -> str:
        with self._lock:
            return "\n".join(self.lines[-count:])


def normalize_subs(value) -> list[str]:
    """Accept a list, a JSON string (from the database) or a comma string."""
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        if text.startswith("["):
            parsed = json_loads(text, [])
            value = parsed if isinstance(parsed, list) else []
        else:
            value = text.split(",")
    if not isinstance(value, (list, tuple)):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def format_selector(preset: str, audio_only: bool = False) -> str:
    if audio_only or (preset or "").lower() == "audio":
        return "bestaudio/best"
    preset = (preset or "1080p").lower()
    if preset in ("best", "highest"):
        return "bv*+ba/b"
    match = re.search(r"(\d{3,4})", preset)
    height = int(match.group(1)) if match else 1080
    return (
        f"bv*[height<={height}]+ba/b[height<={height}]/"
        f"b[height<={height}]/bv*+ba/b"
    )


class Downloader:
    def __init__(self, config: Config):
        self.config = config
        self.cookies = CookieStore(config)

    # ------------------------------------------------------------- helpers
    def _ffmpeg(self) -> str | None:
        return find_ffmpeg(str(self.config.get("tools.ffmpeg", "")))

    def _ffprobe(self) -> str | None:
        return find_ffprobe()

    def _base_opts(self, task: dict, logger: _Logger) -> dict[str, Any]:
        opts: dict[str, Any] = {
            **ytdlp_runtime_options(),
            "quiet": True,
            "no_warnings": True,
            "noprogress": True,
            "logger": logger,
            "socket_timeout": int(self.config.get("network.timeout", 30) or 30),
            "retries": 3,
            "fragment_retries": 5,
            "concurrent_fragment_downloads": 4,
            "continuedl": True,
            "overwrites": False,
            "noplaylist": True,
            "windowsfilenames": False,
            "trim_file_name": 120,
        }
        proxy = str(self.config.get("network.proxy", "") or "").strip()
        if proxy:
            opts["proxy"] = proxy
        rate = str(task.get("rate_limit") or self.config.get("download.rate_limit", "")).strip()
        if rate:
            opts["ratelimit"] = _parse_rate(rate)
        ffmpeg = self._ffmpeg()
        if ffmpeg:
            opts["ffmpeg_location"] = ffmpeg
        cookie_file = self.cookies.file_for(task.get("site", ""))
        if cookie_file:
            opts["cookiefile"] = cookie_file
        headers = (task.get("meta") or {}).get("http_headers")
        if headers:
            opts["http_headers"] = headers
        return opts

    def probe(self, url: str) -> dict[str, Any]:
        """Quick metadata probe used before downloading sniffed streams."""
        opts = {
            **ytdlp_runtime_options(),
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "socket_timeout": 20,
            "noplaylist": True,
        }
        ffmpeg = self._ffmpeg()
        if ffmpeg:
            opts["ffmpeg_location"] = ffmpeg
        with YoutubeDL(opts) as ydl:
            return ydl.extract_info(url, download=False)

    # ------------------------------------------------------------ dash streams
    def _download_dash(
        self, task: dict, dash: dict, control: Control, on_progress, on_stage
    ) -> DownloadResult:
        """Download separate video/audio URLs (Douyin web player) and merge them."""
        staging = Path(task["staging_dir"])
        ffmpeg = self._ffmpeg()

        headers = dict((task.get("meta") or {}).get("http_headers") or {})
        variants = dash.get("variants") or []
        if variants:
            # The page reports every definition as its own complete mp4.
            chosen = _select_variant(
                variants, task.get("format_selector"), bool(task.get("audio_only"))
            )
            if chosen:
                dash = {
                    **dash,
                    "video": chosen["url"],
                    "height": chosen.get("height") or 0,
                    "bitrate": chosen.get("bitrate") or 0,
                }
        video_url = dash["video"]
        audio_url = dash.get("audio") or ""
        container = (task.get("container") or "mp4").lower()
        video_path = staging / "dash-video.mp4"
        audio_path = staging / "dash-audio.m4a"
        output_id = dash.get("id") or task["id"]

        if dash.get("progressive"):
            # Douyin web player serves each definition as one mp4 with audio.
            if task.get("audio_only") and not ffmpeg:
                raise DownloadError("提取音轨需要 ffmpeg，请先安装 ffmpeg 或在设置中配置路径")
            return self._download_progressive(
                task, dash, control, on_progress, on_stage, staging, ffmpeg or "", headers
            )

        if not ffmpeg:
            raise DownloadError("该视频需要 ffmpeg 合并音视频，请先安装 ffmpeg")

        if task.get("audio_only") and audio_url:
            out = staging / f"{output_id}.{'m4a' if container in ('m4a', 'aac') else 'mp3'}"
            total = _probe_stream_size(audio_url, headers)

            def audio_progress(done: int, _total: int) -> None:
                on_progress({
                    "downloaded_bytes": done,
                    "total_bytes": total or _total,
                    "progress": round(min(done / (total or _total) * 100, 99.9), 2)
                    if (total or _total) else 0,
                    "speed": 0, "eta": 0,
                })

            _stream_to_file(audio_url, audio_path, headers, control, audio_progress)
            on_stage("MERGING")
            args = [ffmpeg, "-y", "-v", "error", "-i", str(audio_path), "-vn"]
            if out.suffix == ".m4a":
                args += ["-c:a", "copy"]
            else:
                args += ["-c:a", "libmp3lame", "-q:a", "2"]
            args.append(str(out))
            _run_ffmpeg(args)
            _unlink(audio_path)
            return DownloadResult(
                path=out, info=self._dash_info(task, dash, out),
                size=out.stat().st_size, warning="已从抖音视频中提取音轨",
            )

        v_total = _probe_stream_size(video_url, headers)
        a_total = _probe_stream_size(audio_url, headers) if audio_url else 0
        state = {
            "done": [0, 0], "total": [v_total, a_total],
            "last_t": time.time(), "last_b": 0.0,
        }

        def make_callback(index: int):
            def callback(done: int, total: int) -> None:
                state["done"][index] = done
                if total:
                    state["total"][index] = total
                now = time.time()
                if now - state["last_t"] < 0.4:
                    return
                got = sum(state["done"])
                total_all = sum(value for value in state["total"] if value)
                speed = (got - state["last_b"]) / max(now - state["last_t"], 0.001)
                state["last_t"], state["last_b"] = now, got
                on_progress({
                    "downloaded_bytes": got,
                    "total_bytes": total_all,
                    "progress": round(min(got / total_all * 100, 99.9), 2) if total_all else 0,
                    "speed": speed,
                    "eta": int((total_all - got) / speed) if speed > 0 else 0,
                })
            return callback

        _stream_to_file(video_url, video_path, headers, control, make_callback(0))
        if audio_url:
            _stream_to_file(audio_url, audio_path, headers, control, make_callback(1))

        on_stage("MERGING")
        out = staging / f"{output_id}.mp4"
        base_args = [ffmpeg, "-y", "-v", "error", "-i", str(video_path)]
        if audio_url:
            base_args += ["-i", str(audio_path)]
        try:
            _run_ffmpeg(base_args + ["-c", "copy", "-movflags", "+faststart", str(out)])
        except DownloadError:
            _run_ffmpeg(base_args + ["-c", "copy", str(out)])

        _unlink(video_path)
        _unlink(audio_path)
        warning = "" if audio_url else "未捕获到独立音轨，输出文件可能没有声音"
        return DownloadResult(
            path=out, info=self._dash_info(task, dash, out),
            size=out.stat().st_size, warning=warning,
        )

    @staticmethod
    def _dash_info(task: dict, dash: dict, path: Path) -> dict:
        return {
            "id": dash.get("id") or task["id"],
            "title": task.get("title") or path.stem,
            "uploader": task.get("uploader") or "",
            "extractor_key": task.get("site") or "Douyin",
            "upload_date": "",
            "duration": task.get("duration") or 0,
        }

    def _download_progressive(
        self, task: dict, dash: dict, control: Control, on_progress, on_stage,
        staging: Path, ffmpeg: str, headers: dict,
    ) -> DownloadResult:
        """Download a single mp4 (video + audio already muxed)."""
        url = dash["video"]
        output_id = dash.get("id") or task["id"]
        container = (task.get("container") or "mp4").lower()
        out = staging / f"{output_id}.mp4"
        total = _probe_stream_size(url, headers)
        last = {"t": time.time(), "b": 0.0}

        def progress(done: int, hint: int) -> None:
            total_all = total or hint
            now = time.time()
            if now - last["t"] < 0.4 and done < total_all:
                return
            speed = (done - last["b"]) / max(now - last["t"], 0.001)
            last["t"], last["b"] = now, done
            on_progress({
                "downloaded_bytes": done,
                "total_bytes": total_all,
                "progress": round(min(done / total_all * 100, 99.9), 2) if total_all else 0,
                "speed": speed,
                "eta": int((total_all - done) / speed) if speed > 0 else 0,
            })

        _stream_to_file(url, out, headers, control, progress)
        if task.get("audio_only"):
            on_stage("MERGING")
            audio_out = staging / f"{output_id}.{'m4a' if container in ('m4a', 'aac') else 'mp3'}"
            args = [ffmpeg, "-y", "-v", "error", "-i", str(out), "-vn"]
            args += ["-c:a", "copy"] if audio_out.suffix == ".m4a" else ["-c:a", "libmp3lame", "-q:a", "2"]
            args.append(str(audio_out))
            _run_ffmpeg(args)
            _unlink(out)
            return DownloadResult(
                path=audio_out, info=self._dash_info(task, dash, audio_out),
                size=audio_out.stat().st_size, warning="已从抖音视频中提取音轨",
            )
        return DownloadResult(
            path=out, info=self._dash_info(task, dash, out), size=out.stat().st_size,
        )

    def _download_music(
        self, task: dict, music: dict, control: Control, on_progress, on_stage,
    ) -> DownloadResult:
        """Download an audio stream (QQ Music / NetEase) at the chosen quality."""
        staging = Path(task["staging_dir"])
        chosen = _select_music_variant(
            music.get("variants") or [], task.get("format_selector")
        )
        if not chosen:
            raise DownloadError("没有可用的音频流，请重新解析该歌曲")
        headers = dict((task.get("meta") or {}).get("http_headers") or {})
        provider = str(music.get("provider") or "")
        adapter = _music_adapter(provider)
        if adapter and music.get("id"):
            # Signed play URLs (NetEase, QQ Music vkeys) expire; ask the
            # adapter for the current streams right before downloading. This
            # also picks up qualities unlocked after the task was created
            # (for example right after importing a VIP cookie).
            fresh: list[dict] = []
            try:
                getter = getattr(adapter, "fresh_variants", None)
                if getter:
                    fresh = getter(str(music["id"]), self.config) or []
                else:
                    item = adapter.fresh_variant(
                        str(music["id"]), str(chosen.get("level") or ""), self.config
                    )
                    fresh = [item] if item else []
            except Exception:
                fresh = []
            if fresh:
                picked = _select_music_variant(fresh, task.get("format_selector"))
                if picked and picked.get("url"):
                    chosen = picked
        url = str(chosen.get("url") or "")
        ext = str(chosen.get("ext") or "mp3").lower().lstrip(".") or "mp3"
        output_id = str(music.get("id") or task["id"])
        out = staging / f"{output_id}.{ext}"
        total = int(chosen.get("size") or 0) or _probe_stream_size(url, headers)
        last = {"t": time.time(), "b": 0.0}

        def progress(done: int, hint: int) -> None:
            total_all = total or hint
            now = time.time()
            if now - last["t"] < 0.4 and done < total_all:
                return
            speed = (done - last["b"]) / max(now - last["t"], 0.001)
            last["t"], last["b"] = now, done
            on_progress({
                "downloaded_bytes": done,
                "total_bytes": total_all,
                "progress": round(min(done / total_all * 100, 99.9), 2) if total_all else 0,
                "speed": speed,
                "eta": int((total_all - done) / speed) if speed > 0 else 0,
            })

        try:
            _stream_to_file(url, out, headers, control, progress)
        except (DownloadCancelled, DownloadPaused):
            raise
        except httpx.HTTPStatusError as exc:
            _unlink(out)
            status = exc.response.status_code
            raise DownloadError(f"音频下载失败（HTTP {status}），链接可能已过期，请重试") from exc
        except httpx.HTTPError as exc:
            raise DownloadError(f"音频下载失败：{exc}") from exc
        if not out.exists() or out.stat().st_size <= 0:
            raise DownloadError("音频文件为空，请重试")
        on_stage("MERGING")
        out = self._tag_music(out, music, headers, staging)
        lyrics_music = music
        lyrics = music.get("lyrics")
        has_lrc = isinstance(lyrics, dict) and bool(str(lyrics.get("lrc") or "").strip())
        if not has_lrc and adapter and music.get("id"):
            # Older tasks or a transient resolve failure may not carry lyrics.
            try:
                found = adapter.fresh_lyrics(str(music["id"]), self.config)
            except Exception:
                found = {}
            if found.get("lrc"):
                lyrics_music = {**music, "lyrics": found}
        self._write_lyrics(out, lyrics_music)

        extractor = _PROVIDER_EXTRACTORS.get(provider) or task.get("site") or "Music"
        info = {
            "id": output_id,
            "title": music.get("title") or task.get("title") or out.stem,
            "uploader": music.get("artists") or task.get("uploader") or "",
            "extractor_key": extractor,
            "upload_date": music.get("upload_date") or "",
            "duration": music.get("duration") or task.get("duration") or 0,
            "album": music.get("album") or "",
            "thumbnail": music.get("cover") or task.get("thumbnail") or "",
        }
        return DownloadResult(path=out, info=info, size=out.stat().st_size)

    @staticmethod
    def _write_lyrics(path: Path, music: dict) -> None:
        lyrics = music.get("lyrics")
        if not isinstance(lyrics, dict):
            return
        lrc = str(lyrics.get("lrc") or "").strip()
        translation = str(lyrics.get("translation") or "").strip()
        if not lrc:
            return
        stem = path.stem
        try:
            (path.parent / f"{stem}.lrc").write_text(lrc + "\n", encoding="utf-8")
            if translation and translation != lrc:
                (path.parent / f"{stem}.tlyric.lrc").write_text(
                    translation + "\n", encoding="utf-8"
                )
        except OSError:
            pass

    def _tag_music(
        self, path: Path, music: dict, headers: dict, staging: Path
    ) -> Path:
        """Embed title / artist / album / cover into the audio file when possible."""
        ffmpeg = self._ffmpeg()
        want_meta = bool(self.config.get("format.embed_metadata", True))
        want_cover = bool(self.config.get("format.embed_thumbnail", True))
        if not ffmpeg or (not want_meta and not want_cover):
            return path
        cover_path = None
        cover = str(music.get("cover") or "")
        if want_cover and cover:
            try:
                with httpx.Client(headers=headers, timeout=20, follow_redirects=True) as client:
                    resp = client.get(cover)
                    resp.raise_for_status()
                    cover_path = staging / "music-cover.jpg"
                    cover_path.write_bytes(resp.content)
            except Exception:
                cover_path = None
        tagged = staging / f"tagged{path.suffix}"

        def build(with_cover: bool) -> list[str]:
            args = [ffmpeg, "-y", "-v", "error", "-i", str(path)]
            if with_cover and cover_path:
                args += ["-i", str(cover_path), "-map", "0:a", "-map", "1:v", "-c", "copy"]
                if path.suffix.lower() == ".mp3":
                    args += [
                        "-id3v2_version", "3",
                        "-metadata:s:v", "title=Album cover",
                        "-metadata:s:v", "comment=Cover (front)",
                    ]
                else:
                    args += ["-disposition:v:0", "attached_pic"]
            else:
                args += ["-map", "0", "-c", "copy"]
            if want_meta:
                for key, value in (
                    ("title", str(music.get("title") or "")),
                    ("artist", str(music.get("artists") or "")),
                    ("album", str(music.get("album") or "")),
                ):
                    if value:
                        args += ["-metadata", f"{key}={value}"]
            args.append(str(tagged))
            return args

        attempts = [True, False] if cover_path else [False]
        for with_cover in attempts:
            try:
                _unlink(tagged)
                _run_ffmpeg(build(with_cover))
            except Exception:
                continue
            if tagged.exists() and tagged.stat().st_size > 0:
                try:
                    path.unlink()
                    tagged.replace(path)
                except OSError:
                    pass
                break
        _unlink(tagged)
        if cover_path:
            _unlink(cover_path)
        return path

    # -------------------------------------------------------------- download
    def download(
        self,
        task: dict,
        control: Control,
        on_progress: Callable[[dict], None],
        on_stage: Callable[[str], None],
    ) -> DownloadResult:
        staging = Path(task["staging_dir"])
        staging.mkdir(parents=True, exist_ok=True)
        logger = _Logger()

        meta = task.get("meta") if isinstance(task.get("meta"), dict) else {}
        music = meta.get("music") if meta else None
        if music and music.get("variants"):
            return self._download_music(task, music, control, on_progress, on_stage)
        dash = meta.get("dash") if meta else None
        if dash and dash.get("video"):
            return self._download_dash(task, dash, control, on_progress, on_stage)

        preset = task.get("format_selector") or "1080p"
        audio_only = bool(task.get("audio_only"))
        container = (task.get("container") or "mp4").lower()
        subs = normalize_subs(task.get("subs"))

        opts = self._base_opts(task, logger)
        opts.update({
            "paths": {"home": str(staging), "temp": str(staging)},
            "outtmpl": {"default": "%(id)s.%(ext)s"},
            "format": format_selector(preset, audio_only),
            "progress_hooks": [_make_progress_hook(control, on_progress, on_stage)],
            "postprocessor_hooks": [_make_pp_hook(control, on_stage)],
        })

        postprocessors: list[dict[str, Any]] = []
        if audio_only or (preset or "").lower() == "audio":
            codec = container if container in AUDIO_CODECS else "mp3"
            opts["merge_output_format"] = codec
            postprocessors.append({
                "key": "FFmpegExtractAudio",
                "preferredcodec": codec,
                "preferredquality": "0",
            })
        else:
            opts["merge_output_format"] = container if container in VIDEO_CONTAINERS else "mp4"

        if subs:
            opts.update({
                "writesubtitles": True,
                "writeautomaticsub": True,
                "subtitleslangs": list(subs),
                "subtitlesformat": "srt/best",
            })

        if self.config.get("format.embed_metadata", True) and self._ffmpeg():
            postprocessors.append({"key": "FFmpegMetadata"})
        warnings: list[str] = []
        want_thumbnail = self.config.get("format.embed_thumbnail", True) and not audio_only
        if want_thumbnail and self._ffmpeg() and self._ffprobe():
            opts["writethumbnail"] = True
            postprocessors.append({"key": "EmbedThumbnail"})
        elif want_thumbnail and self._ffmpeg():
            warnings.append("未找到 ffprobe，已跳过封面嵌入（不影响视频本身）")
        if postprocessors:
            opts["postprocessors"] = postprocessors

        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(task["url"], download=True)
        except (DownloadPaused, DownloadCancelled):
            raise
        except DownloadError as exc:
            if control.cancel.is_set():
                raise DownloadCancelled() from exc
            if control.pause.is_set():
                raise DownloadPaused() from exc
            recovered = _recover_postprocessing(exc, staging, task, logger)
            if recovered is not None:
                recovered.warning = "; ".join(filter(None, [recovered.warning, *warnings]))
                return recovered
            raise DownloadError(_clean_error(str(exc), logger)) from exc
        except Exception as exc:
            if control.cancel.is_set():
                raise DownloadCancelled() from exc
            if control.pause.is_set():
                raise DownloadPaused() from exc
            raise DownloadError(_clean_error(f"{type(exc).__name__}: {exc}", logger)) from exc

        if control.cancel.is_set():
            raise DownloadCancelled()
        if control.pause.is_set():
            raise DownloadPaused()

        if isinstance(info, dict) and info.get("entries"):
            entries = [e for e in info["entries"] if e]
            if entries:
                info = entries[0]
        info = info or {}

        path = pick_media_file(staging)
        if path is None:
            raise DownloadError(
                "下载结束但没有找到输出文件，可能被平台限制。\n" + logger.tail()
            )

        size = path.stat().st_size
        if size <= 0:
            cleanup_staging(staging)
            raise DownloadError("输出文件为空，下载可能被中断")

        # normalize upload_date so the organizer can format it
        if not info.get("upload_date") and info.get("timestamp"):
            info["upload_date"] = time.strftime(
                "%Y%m%d", time.localtime(int(info["timestamp"]))
            )
        return DownloadResult(
            path=path, info=info, size=size, warning="; ".join(warnings)
        )


_MUSIC_LEVELS = ("lossless", "exhigh", "higher", "standard")
_PROVIDER_EXTRACTORS = {"netease": "NeteaseMusic", "qqmusic": "QQMusic"}


def _music_adapter(provider: str):
    """Return the resolve adapter that can refresh signed URLs for a provider."""
    if provider not in _PROVIDER_EXTRACTORS:
        return None
    try:
        return importlib.import_module(f"vidc.resolve.adapters.{provider}")
    except Exception:
        return None


def _select_music_variant(variants: list[dict], preset: str | None = None) -> dict | None:
    """Pick a music quality: exact level first, else the closest lower level."""
    order = {level: index for index, level in enumerate(_MUSIC_LEVELS)}
    items = [
        v for v in variants
        if isinstance(v, dict) and v.get("url") and v.get("level") in order
    ]
    if not items:
        return None
    items.sort(key=lambda v: (order[v["level"]], -int(v.get("br") or 0)))
    label = (preset or "").strip().lower()
    if label in order:
        wanted = order[label]
        for item in items:
            if order[item["level"]] >= wanted:
                return item
        return items[-1]
    # "best" / "1080p" / "audio" / ... all mean the highest available quality.
    return items[0]


def _select_variant(
    variants: list[dict], preset: str | None, audio_only: bool = False
) -> dict | None:
    """Pick the variant matching the requested height, else the closest lower one."""
    items = [v for v in variants if isinstance(v, dict) and v.get("url")]
    if not items:
        return None
    items.sort(
        key=lambda v: (int(v.get("height") or 0), int(v.get("bitrate") or 0)),
        reverse=True,
    )
    label = (preset or "").lower()
    if audio_only or label in ("", "best", "highest", "audio"):
        return items[0]
    match = re.search(r"(\d{3,4})", label)
    if not match:
        return items[0]
    target = int(match.group(1))
    for item in items:
        if int(item.get("height") or 0) <= target:
            return item
    return items[-1]


def _probe_stream_size(url: str, headers: dict) -> int:
    if not url:
        return 0
    try:
        with httpx.Client(
            headers={**headers, "Range": "bytes=0-0"},
            timeout=20,
            follow_redirects=True,
        ) as client:
            resp = client.get(url)
            content_range = resp.headers.get("content-range") or ""
            if "/" in content_range:
                return int(content_range.rsplit("/", 1)[-1])
            return int(resp.headers.get("content-length") or 0)
    except Exception:
        return 0


def _stream_to_file(url: str, dest: Path, headers: dict, control: Control, on_bytes) -> None:
    existing = dest.stat().st_size if dest.exists() else 0
    request_headers = dict(headers)
    if existing:
        request_headers["Range"] = f"bytes={existing}-"
    with httpx.stream(
        "GET", url, headers=request_headers, timeout=60, follow_redirects=True
    ) as resp:
        resp.raise_for_status()
        mode = "ab" if existing and resp.status_code == 206 else "wb"
        if mode == "wb":
            existing = 0
        total = existing + int(resp.headers.get("content-length") or 0)
        done = existing
        with open(dest, mode) as fh:
            for chunk in resp.iter_bytes(256 * 1024):
                if control.cancel.is_set():
                    raise DownloadCancelled()
                if control.pause.is_set():
                    raise DownloadPaused()
                fh.write(chunk)
                done += len(chunk)
                on_bytes(done, total)


def _run_ffmpeg(args: list[str]) -> None:
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=1800)
    except (OSError, subprocess.SubprocessError) as exc:
        raise DownloadError(f"ffmpeg 启动失败：{exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise DownloadError("ffmpeg 处理失败：" + (detail[-400:] or f"退出码 {proc.returncode}"))


def _unlink(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass


def _recover_postprocessing(
    exc: Exception, staging: Path, task: dict, logger: _Logger
) -> DownloadResult | None:
    """Keep an already-downloaded file when only cosmetic postprocessing failed.

    Merging / audio extraction failures are not recovered: the remaining file
    could be a video-only stream or the wrong media type.
    """
    message = str(exc)
    low = message.lower()
    cosmetic = (
        "postprocessing:" in low
        and ("embed" in low or "ffprobe" in low)
        and "merger" not in low
        and "extractaudio" not in low
    )
    if not cosmetic:
        return None
    path = pick_media_file(staging)
    if path is None:
        return None
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size <= 0:
        return None
    first_line = next(
        (line.strip() for line in _clean_error(message, logger).splitlines() if line.strip()),
        "后处理失败",
    )
    info = {
        "id": path.stem.split(".")[0],
        "title": task.get("title") or path.stem,
        "uploader": task.get("uploader") or "",
        "extractor_key": task.get("site") or "",
        "upload_date": "",
    }
    return DownloadResult(
        path=path, info=info, size=size,
        warning=f"后处理失败，已保留原始文件：{first_line}",
    )


def _make_progress_hook(control: Control, on_progress, on_stage):
    def hook(data: dict) -> None:
        if control.cancel.is_set():
            raise DownloadCancelled()
        if control.pause.is_set():
            raise DownloadPaused()
        status = data.get("status")
        if status == "downloading":
            total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
            downloaded = data.get("downloaded_bytes") or 0
            percent = (downloaded / total * 100) if total else 0
            on_progress({
                "downloaded_bytes": int(downloaded),
                "total_bytes": int(total),
                "progress": round(min(percent, 99.9), 2),
                "speed": data.get("speed") or 0,
                "eta": int(data.get("eta") or 0),
            })
        elif status == "finished":
            total = data.get("total_bytes") or data.get("downloaded_bytes") or 0
            on_progress({
                "downloaded_bytes": int(total),
                "total_bytes": int(total),
                "progress": 99.9,
                "speed": 0,
                "eta": 0,
            })
            on_stage("MERGING")

    return hook


def _make_pp_hook(control: Control, on_stage):
    def hook(data: dict) -> None:
        if control.cancel.is_set():
            raise DownloadCancelled()
        if control.pause.is_set():
            raise DownloadPaused()
        if data.get("status") == "started":
            on_stage("MERGING")

    return hook


def _clean_error(message: str, logger: _Logger) -> str:
    hint = youtube_login_hint(message)
    if hint:
        return hint
    text = re.sub(r"^\s*ERROR:\s*", "", message).strip()
    lines: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line in lines:
            continue
        if "Extracting URL" in line or "Downloading webpage" in line:
            continue
        lines.append(line)
    if not lines:
        lines = logger.lines[-4:]
    if len(lines) > 6:
        lines = lines[:5] + ["…"]
    return "\n".join(lines)[:600]


def _parse_rate(rate: str) -> int | None:
    match = re.match(r"^\s*([\d.]+)\s*([kKmMgG]?)\s*$", rate)
    if not match:
        return None
    value = float(match.group(1))
    unit = match.group(2).upper()
    factor = {"": 1, "K": 1024, "M": 1024 ** 2, "G": 1024 ** 3}[unit]
    return int(value * factor)


def describe_bytes(value: int) -> str:
    return human_size(value)
