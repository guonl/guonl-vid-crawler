from __future__ import annotations

import importlib
import pkgutil
from pathlib import Path
from typing import Any

from ...config import Config

_loaded: list[Any] = []
_dir = Path(__file__).parent


def load_adapters(force: bool = False) -> list[Any]:
    global _loaded
    if _loaded and not force:
        return _loaded
    modules = []
    for info in pkgutil.iter_modules([str(_dir)]):
        if info.name.startswith("_"):
            continue
        try:
            module = importlib.import_module(f"{__name__}.{info.name}")
        except Exception:
            continue
        if hasattr(module, "resolve") and hasattr(module, "DOMAINS"):
            modules.append(module)
    _loaded = modules
    return modules


def list_adapters() -> list[dict]:
    return [
        {
            "name": module.__name__.rsplit(".", 1)[-1],
            "domains": list(getattr(module, "DOMAINS", [])),
            "description": getattr(module, "__doc__", "") or "",
        }
        for module in load_adapters()
    ]


def matches(module: Any, url: str) -> bool:
    domains = getattr(module, "DOMAINS", []) or []
    if "*" in domains:
        return True
    low = url.lower()
    return any(domain.lower() in low for domain in domains)


def resolve(url: str, config: Config) -> dict | None:
    """Try every adapter that claims the URL; return None when none succeed."""
    for module in load_adapters():
        if not matches(module, url):
            continue
        try:
            result = module.resolve(url, config)
        except Exception:
            continue
        if result:
            return result
    return None
