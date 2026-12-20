from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class Format:
    id: str
    ext: str = ""
    height: int = 0
    width: int = 0
    vcodec: str = ""
    acodec: str = ""
    filesize: int = 0
    fps: float = 0
    tbr: float = 0
    note: str = ""

    @property
    def resolution(self) -> str:
        if self.height:
            return f"{self.height}p"
        if self.width:
            return f"{self.width}w"
        return "-"

    @property
    def audio_only(self) -> bool:
        return not self.vcodec or self.vcodec == "none"


@dataclass
class MediaInfo:
    url: str = ""
    site: str = ""
    title: str = ""
    uploader: str = ""
    duration: float = 0
    thumbnail: str = ""
    description: str = ""
    is_playlist: bool = False
    entries: list[dict[str, Any]] = field(default_factory=list)
    formats: list[Format] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["formats"] = [asdict(f) | {"resolution": f.resolution} for f in self.formats]
        return data


STATUS_LABELS = {
    "PENDING": "待解析",
    "RESOLVING": "解析中",
    "QUEUED": "排队中",
    "DOWNLOADING": "下载中",
    "MERGING": "合并中",
    "PAUSED": "已暂停",
    "COMPLETED": "已完成",
    "FAILED": "失败",
    "NEED_LOGIN": "需登录",
    "CANCELED": "已取消",
}

ACTIVE_STATUSES = ("DOWNLOADING", "MERGING", "RESOLVING")
