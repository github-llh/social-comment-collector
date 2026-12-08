from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class Platform(str, Enum):
    DOUYIN = "douyin"
    XHS = "xhs"

    @property
    def label(self) -> str:
        return {"douyin": "抖音", "xhs": "小红书"}[self.value]


class TaskStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    NEED_ACTION = "need_action"   # 需要人工扫码 / 过验证码
    DONE = "done"
    FAILED = "failed"
    STOPPED = "stopped"


@dataclass(slots=True)
class ContentItem:
    """一条搜索结果（抖音视频 / 小红书笔记）。"""

    platform: str
    content_id: str
    title: str = ""
    author_name: str = ""
    author_id: str = ""
    url: str = ""
    xsec_token: str = ""
    publish_time: int = 0
    like_count: int = 0
    comment_count: int = 0
    raw: Any = field(default=None, repr=False)


@dataclass(slots=True)
class CommentItem:
    """一条评论（含接口内嵌回复）。"""

    platform: str
    content_id: str
    comment_id: str
    text: str = ""
    parent_id: str = ""
    is_reply: int = 0
    like_count: int = 0
    ip_location: str = ""
    publish_time: int = 0
    author_name: str = ""
    author_id: str = ""
    sub_count: int = 0
    raw: Any = field(default=None, repr=False)


@dataclass(slots=True)
class CollectTask:
    id: int
    platform: str
    keyword: str
    params: dict[str, Any]
    status: str
    error: str = ""
    created_at: str = ""
    started_at: str = ""
    finished_at: str = ""
    stats: dict[str, Any] = field(default_factory=dict)
    checkpoint: dict[str, Any] = field(default_factory=dict)

    @property
    def max_contents(self) -> int:
        return int(self.params.get("max_contents") or 0)

    @property
    def max_comments(self) -> int:
        return int(self.params.get("max_comments") or 0)


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def loads(text: str, default: Any = None) -> Any:
    if not text:
        return default
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return default
