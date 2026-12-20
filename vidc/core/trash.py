from __future__ import annotations

import os
import shutil
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import quote


class TrashError(RuntimeError):
    """文件无法移入系统回收站。"""


def _unique_path(directory: Path, name: str) -> Path:
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, suffix = os.path.splitext(name)
    index = 2
    while True:
        candidate = directory / f"{stem} {index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def _freedesktop_trash() -> Path:
    data_home = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(data_home) / "Trash"


def move_to_trash(path: Path) -> Path:
    """把文件移到系统回收站，返回移动后的路径。"""
    source = Path(path)
    if not source.exists():
        raise TrashError("文件不存在，可能已被移动或删除")

    if sys.platform == "darwin":
        # macOS：放进 ~/.Trash，访达的“回收站”里可以直接还原
        trash_root = Path.home() / ".Trash"
        try:
            trash_root.mkdir(parents=True, exist_ok=True)
            target = _unique_path(trash_root, source.name)
            shutil.move(str(source), str(target))
        except OSError as exc:
            raise TrashError(f"移到回收站失败：{exc}") from exc
        return target

    if sys.platform.startswith("linux"):
        # freedesktop.org 回收站规范
        trash_root = _freedesktop_trash()
        files_dir = trash_root / "files"
        info_dir = trash_root / "info"
        try:
            files_dir.mkdir(parents=True, exist_ok=True)
            info_dir.mkdir(parents=True, exist_ok=True)
            target = _unique_path(files_dir, source.name)
            info_file = _unique_path(info_dir, f"{target.name}.trashinfo")
            info_file.write_text(
                "[Trash Info]\n"
                f"Path={quote(str(source.resolve()))}\n"
                f"DeletionDate={datetime.now().strftime('%Y-%m-%dT%H:%M:%S')}\n",
                encoding="utf-8",
            )
            shutil.move(str(source), str(target))
        except OSError as exc:
            raise TrashError(f"移到回收站失败：{exc}") from exc
        return target

    try:
        from send2trash import send2trash
    except ImportError as exc:
        raise TrashError("当前系统需要先安装 send2trash 才能删除到回收站") from exc
    try:
        send2trash(str(source))
    except OSError as exc:
        raise TrashError(f"移到回收站失败：{exc}") from exc
    return source
