"""接口响应 → 领域对象的纯函数解析层。

只做字段映射与容错，不碰网络与浏览器，方便用固定 fixture 做离线单测。
"""
from __future__ import annotations

import re
from typing import Any

from .models import CommentItem, ContentItem

_COUNT_SUFFIX = {"万": 10_000, "w": 10_000, "W": 10_000, "亿": 100_000_000, "k": 1_000, "K": 1_000}


def parse_count(value: Any) -> int:
    """把 "1.2万" / "1234" / "10+" / 1234 这类计数统一成整数。"""
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value).strip().replace(",", "").replace("+", "")
    if not text:
        return 0
    match = re.match(r"^(\d+(?:\.\d+)?)\s*([万wW亿kK]?)$", text)
    if not match:
        return 0
    number = float(match.group(1))
    suffix = match.group(2)
    if suffix:
        number *= _COUNT_SUFFIX.get(suffix, 1)
    return int(number)


def to_seconds(value: Any) -> int:
    """时间戳归一化成秒：兼容秒、毫秒、字符串。"""
    if value is None or value == "":
        return 0
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return 0
    if number > 10_000_000_000:  # 毫秒
        number //= 1000
    return number


def as_dict(payload: Any) -> dict[str, Any]:
    return payload if isinstance(payload, dict) else {}


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def text_of(value: Any) -> str:
    return "" if value is None else str(value)


# ---------------------------------------------------------------- 抖音


def parse_douyin_search(payload: Any) -> list[ContentItem]:
    body = as_dict(payload)
    items: list[ContentItem] = []
    for entry in as_list(body.get("data")):
        info = as_dict(entry).get("aweme_info")
        if not isinstance(info, dict):
            continue
        content_id = text_of(info.get("aweme_id") or info.get("awemeId") or info.get("group_id")).strip()
        if not content_id:
            continue
        author = as_dict(info.get("author"))
        stats = as_dict(info.get("statistics"))
        items.append(
            ContentItem(
                platform="douyin",
                content_id=content_id,
                title=text_of(info.get("desc") or info.get("preview_title")),
                author_name=text_of(author.get("nickname")),
                author_id=text_of(author.get("uid") or author.get("sec_uid")),
                url=f"https://www.douyin.com/video/{content_id}",
                publish_time=to_seconds(info.get("create_time")),
                like_count=parse_count(stats.get("digg_count")),
                comment_count=parse_count(stats.get("comment_count")),
                raw=entry,
            )
        )
    return items


def _douyin_comment(raw: dict[str, Any], content_id: str, parent_id: str = "") -> CommentItem:
    user = as_dict(raw.get("user"))
    return CommentItem(
        platform="douyin",
        content_id=content_id,
        comment_id=text_of(raw.get("cid") or raw.get("comment_id")).strip(),
        text=text_of(raw.get("text")),
        parent_id=parent_id,
        is_reply=1 if parent_id else 0,
        like_count=parse_count(raw.get("digg_count")),
        ip_location=text_of(raw.get("ip_label")),
        publish_time=to_seconds(raw.get("create_time")),
        author_name=text_of(user.get("nickname")),
        author_id=text_of(user.get("uid") or user.get("sec_uid")),
        sub_count=parse_count(raw.get("reply_comment_total")),
        raw=raw,
    )


def parse_douyin_comments(payload: Any, content_id: str) -> list[CommentItem]:
    body = as_dict(payload)
    result: list[CommentItem] = []
    for raw in as_list(body.get("comments")):
        if not isinstance(raw, dict):
            continue
        item = _douyin_comment(raw, content_id)
        if not item.comment_id:
            continue
        result.append(item)
        for reply in as_list(raw.get("reply_comment")):
            if not isinstance(reply, dict):
                continue
            child = _douyin_comment(reply, content_id, parent_id=item.comment_id)
            if child.comment_id and child.comment_id != item.comment_id:
                result.append(child)
    return result


def douyin_has_more(payload: Any) -> bool:
    body = as_dict(payload)
    return bool(body.get("has_more"))


# ---------------------------------------------------------------- 小红书


def parse_xhs_search(payload: Any) -> list[ContentItem]:
    body = as_dict(payload)
    data = as_dict(body.get("data"))
    items: list[ContentItem] = []
    for entry in as_list(data.get("items")):
        entry = as_dict(entry)
        card = as_dict(entry.get("note_card"))
        if not card:
            continue
        content_id = text_of(entry.get("id") or entry.get("note_id")).strip()
        if not content_id:
            continue
        user = as_dict(card.get("user"))
        interact = as_dict(card.get("interact_info"))
        token = text_of(entry.get("xsec_token"))
        items.append(
            ContentItem(
                platform="xhs",
                content_id=content_id,
                title=text_of(card.get("display_title") or card.get("title") or card.get("desc")).strip(),
                author_name=text_of(user.get("nickname")),
                author_id=text_of(user.get("user_id") or user.get("userId")),
                url=xhs_note_url(content_id, token),
                xsec_token=token,
                publish_time=to_seconds(card.get("time")),
                like_count=parse_count(interact.get("liked_count")),
                comment_count=parse_count(interact.get("comment_count")),
                raw=entry,
            )
        )
    return items


def xhs_note_url(note_id: str, xsec_token: str = "") -> str:
    url = f"https://www.xiaohongshu.com/explore/{note_id}"
    if xsec_token:
        url = f"{url}?xsec_token={xsec_token}&xsec_source=pc_search"
    return url


def _xhs_comment(raw: dict[str, Any], content_id: str, parent_id: str = "") -> CommentItem:
    user = as_dict(raw.get("user_info"))
    return CommentItem(
        platform="xhs",
        content_id=content_id,
        comment_id=text_of(raw.get("id") or raw.get("comment_id")).strip(),
        text=text_of(raw.get("content")),
        parent_id=parent_id,
        is_reply=1 if parent_id else 0,
        like_count=parse_count(raw.get("like_count")),
        ip_location=text_of(raw.get("ip_location")),
        publish_time=to_seconds(raw.get("create_time")),
        author_name=text_of(user.get("nickname")),
        author_id=text_of(user.get("user_id") or user.get("userId")),
        sub_count=parse_count(raw.get("sub_comment_count")),
        raw=raw,
    )


def parse_xhs_comments(payload: Any, content_id: str) -> list[CommentItem]:
    body = as_dict(payload)
    data = as_dict(body.get("data"))
    result: list[CommentItem] = []
    for raw in as_list(data.get("comments")):
        if not isinstance(raw, dict):
            continue
        item = _xhs_comment(raw, content_id)
        if not item.comment_id:
            continue
        result.append(item)
        for reply in as_list(raw.get("sub_comments")):
            if not isinstance(reply, dict):
                continue
            child = _xhs_comment(reply, content_id, parent_id=item.comment_id)
            if child.comment_id and child.comment_id != item.comment_id:
                result.append(child)
    return result


def xhs_has_more(payload: Any) -> bool:
    body = as_dict(payload)
    data = as_dict(body.get("data"))
    if "has_more" in data:
        return bool(data.get("has_more"))
    return bool(body.get("has_more"))


def xhs_ok(payload: Any) -> bool:
    """小红书业务错误（如 -104 未登录）时 code != 0。"""
    body = as_dict(payload)
    return int(body.get("code") or 0) == 0


def api_error_message(payload: Any) -> str:
    body = as_dict(payload)
    for key in ("status_msg", "msg", "message"):
        if body.get(key):
            return text_of(body[key])
    if body.get("code") not in (None, 0):
        return f"code={body.get('code')}"
    return ""
