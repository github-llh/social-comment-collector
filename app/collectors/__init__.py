from __future__ import annotations

from typing import Any, Callable

from .base import BlockedError, CollectorError, LoginRequiredError, ResponseCatcher, StoppedError
from .douyin import DouyinCollector
from .xhs import XhsCollector

COLLECTORS: dict[str, type] = {
    "douyin": DouyinCollector,
    "xhs": XhsCollector,
}

__all__ = [
    "COLLECTORS",
    "BlockedError",
    "CollectorError",
    "LoginRequiredError",
    "ResponseCatcher",
    "StoppedError",
    "make_collector",
]


def make_collector(
    platform: str,
    browser: Any,
    settings: Any,
    task: Any,
    emit: Callable[[str, dict[str, Any]], None],
    should_stop: Callable[[], bool],
):
    cls = COLLECTORS.get(platform)
    if cls is None:
        raise ValueError(f"不支持的平台：{platform}")
    return cls(browser, settings, task, emit, should_stop)
