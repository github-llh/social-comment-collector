from __future__ import annotations

import csv
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import db
from .config import get_settings

PLATFORM_LABEL = {"douyin": "抖音", "xhs": "小红书"}

COLUMNS: list[tuple[str, str, int]] = [
    ("platform_label", "平台", 8),
    ("keyword", "搜索关键词", 16),
    ("content_title", "内容标题", 40),
    ("content_id", "内容ID", 22),
    ("content_url", "内容链接", 46),
    ("comment_id", "评论ID", 24),
    ("parent_id", "父评论ID", 24),
    ("is_reply_label", "类型", 8),
    ("author_name", "评论作者", 18),
    ("author_id", "作者ID", 26),
    ("text", "评论内容", 60),
    ("like_count", "点赞数", 9),
    ("ip_location", "IP属地", 10),
    ("publish_time_label", "评论时间", 20),
    ("sub_count", "子评论数", 9),
    ("collected_at", "采集时间", 20),
]


def _fmt_time(ts: Any) -> str:
    try:
        value = int(ts)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M:%S")


def build_rows(task_id: int) -> list[dict[str, Any]]:
    rows = []
    for item in db.all_comments_for_task(task_id):
        rows.append({
            "platform_label": PLATFORM_LABEL.get(item["platform"], item["platform"]),
            "keyword": item.get("keyword") or "",
            "content_title": item.get("content_title") or "",
            "content_id": item["content_id"],
            "content_url": (
                f"https://www.douyin.com/video/{item['content_id']}"
                if item["platform"] == "douyin"
                else f"https://www.xiaohongshu.com/explore/{item['content_id']}"
            ),
            "comment_id": item["comment_id"],
            "parent_id": item.get("parent_id") or "",
            "is_reply_label": "回复" if item.get("is_reply") else "主评论",
            "author_name": item.get("author_name") or "",
            "author_id": item.get("author_id") or "",
            "text": item.get("text") or "",
            "like_count": item.get("like_count") or 0,
            "ip_location": item.get("ip_location") or "",
            "publish_time_label": _fmt_time(item.get("publish_time")),
            "sub_count": item.get("sub_count") or 0,
            "collected_at": item.get("created_at") or "",
        })
    return rows


def export_dir() -> Path:
    path = get_settings().data_root / "exports"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _target(task_id: int, fmt: str) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return export_dir() / f"task{task_id}-comments-{stamp}.{fmt}"


def write_csv(rows: Iterable[dict[str, Any]], path: Path) -> Path:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow([title for _, title, _ in COLUMNS])
        for row in rows:
            writer.writerow([row.get(key, "") for key, _, _ in COLUMNS])
    return path


def write_xlsx(rows: Iterable[dict[str, Any]], path: Path) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "评论"
    header_fill = PatternFill("solid", fgColor="F2F4F7")
    for idx, (_, title, width) in enumerate(COLUMNS, 1):
        cell = ws.cell(row=1, column=idx, value=title)
        cell.font = Font(bold=True)
        cell.fill = header_fill
        cell.alignment = Alignment(vertical="center")
        ws.column_dimensions[get_column_letter(idx)].width = width
    for r, row in enumerate(rows, 2):
        for c, (key, _, _) in enumerate(COLUMNS, 1):
            cell = ws.cell(row=r, column=c, value=row.get(key, ""))
            if key in ("text", "content_title"):
                cell.alignment = Alignment(wrap_text=False, vertical="top")
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{max(1, ws.max_row)}"
    wb.save(path)
    return path


def export_task(task_id: int, fmt: str) -> Path:
    rows = build_rows(task_id)
    path = _target(task_id, fmt)
    if fmt == "xlsx":
        return write_xlsx(rows, path)
    return write_csv(rows, path)
