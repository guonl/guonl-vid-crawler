from __future__ import annotations

import copy
import os
import threading
from pathlib import Path
from typing import Any

try:
    import tomllib
except ModuleNotFoundError:  # pragma: no cover - python < 3.11
    import tomli as tomllib  # type: ignore

import tomli_w

APP_DIR = Path(os.environ.get("VIDC_HOME", str(Path.home() / ".config" / "vidc")))
CONFIG_PATH = Path(os.environ.get("VIDC_CONFIG", str(APP_DIR / "config.toml")))

DEFAULTS: dict[str, Any] = {
    "download": {
        "dir": "~/Downloads/vidc",
        "template": "{site}/{uploader}/{upload_date}_{title} [{id}]",
        "music_dir": "~/Downloads/vidc-music",
        "music_template": "{site}/{uploader}/{upload_date}_{title} [{id}]",
        "concurrency": 3,
        "per_site_concurrency": 1,
        "rate_limit": "",
        "retries": 3,
        "min_free_gb": 1.0,
    },
    "format": {
        "default": "1080p",
        "container": "mp4",
        "write_subs": True,
        "embed_thumbnail": True,
        "embed_metadata": True,
    },
    "network": {
        "proxy": "",
        "timeout": 30,
    },
    "server": {
        "host": "127.0.0.1",
        "port": 8765,
    },
    "tools": {
        "ffmpeg": "",
    },
    "cookies": {
        "dir": "~/.config/vidc/cookies",
    },
    "sites": {},
}

FORMAT_PRESETS = ("best", "2160p", "1080p", "720p", "480p", "audio")


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _parse_env_value(raw: str) -> Any:
    lowered = raw.strip().lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    try:
        return int(raw)
    except ValueError:
        pass
    try:
        return float(raw)
    except ValueError:
        pass
    return raw


class Config:
    """Thread-safe config wrapper around a TOML file."""

    def __init__(self, path: Path | None = None):
        self.path = Path(path or CONFIG_PATH)
        self._lock = threading.RLock()
        self.data = copy.deepcopy(DEFAULTS)
        self.reload()

    # ------------------------------------------------------------------ io
    def reload(self) -> None:
        with self._lock:
            disk: dict[str, Any] = {}
            if self.path.exists():
                try:
                    with self.path.open("rb") as fh:
                        disk = tomllib.load(fh)
                except Exception as exc:  # corrupted file should not kill the app
                    raise ConfigError(f"配置文件解析失败: {self.path}: {exc}") from exc
            self.data = _deep_merge(DEFAULTS, disk)

    def save(self) -> None:
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            with tmp.open("wb") as fh:
                tomli_w.dump(self.data, fh)
            tmp.replace(self.path)

    # --------------------------------------------------------------- access
    def get(self, dotted: str, default: Any = None) -> Any:
        with self._lock:
            node: Any = self.data
            for part in dotted.split("."):
                if not isinstance(node, dict) or part not in node:
                    return default
                node = node[part]
            return node

    def set(self, dotted: str, value: Any) -> Any:
        """Set a dotted key, coercing strings to the type of the existing value."""
        with self._lock:
            parts = dotted.split(".")
            node = self.data
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            old = node.get(parts[-1])
            if isinstance(value, str) and old is not None and not isinstance(old, str):
                value = _parse_env_value(value)
            elif isinstance(value, str) and old is None:
                value = _parse_env_value(value)
            node[parts[-1]] = value
            return value

    def update(self, patch: dict) -> None:
        with self._lock:
            # pick up changes written by another process (e.g. the CLI) so a
            # running server does not overwrite them with stale memory state
            try:
                self.reload()
            except ConfigError:
                pass
            self.data = _deep_merge(self.data, patch)
            self.save()

    def as_dict(self) -> dict:
        with self._lock:
            return copy.deepcopy(self.data)

    # ------------------------------------------------------------- helpers
    @property
    def download_dir(self) -> Path:
        return Path(os.path.expanduser(str(self.get("download.dir")))).resolve()

    @property
    def music_dir(self) -> Path:
        return Path(os.path.expanduser(str(self.get("download.music_dir")))).resolve()

    @property
    def cookie_dir(self) -> Path:
        return Path(os.path.expanduser(str(self.get("cookies.dir")))).resolve()

    @property
    def concurrency(self) -> int:
        return max(1, int(self.get("download.concurrency", 3)))

    @property
    def per_site_concurrency(self) -> int:
        return max(1, int(self.get("download.per_site_concurrency", 1)))

    @property
    def max_retries(self) -> int:
        return max(0, int(self.get("download.retries", 3)))

    @property
    def template(self) -> str:
        return str(self.get("download.template") or DEFAULTS["download"]["template"])

    @property
    def music_template(self) -> str:
        return str(self.get("download.music_template") or DEFAULTS["download"]["music_template"])

    @property
    def server_host(self) -> str:
        return str(self.get("server.host", "127.0.0.1"))

    @property
    def server_port(self) -> int:
        return int(self.get("server.port", 8765))

    def site_option(self, site: str, key: str, default: Any = None) -> Any:
        return self.get(f"sites.{site}.{key}", default)


class ConfigError(RuntimeError):
    pass
