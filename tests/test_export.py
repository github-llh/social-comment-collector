from __future__ import annotations

import csv

from openpyxl import load_workbook

from app import db, exporters
from app.models import CommentItem, ContentItem


def seed(task_id: int) -> None:
    db.upsert_contents(
        [
            ContentItem(
                platform="douyin",
                content_id="c1",
                title="周末露营装备清单",
                author_name="阿野",
                url="https://www.douyin.com/video/c1",
            )
        ],
        task_id,
    )
    db.upsert_comments(
        [
            CommentItem(
                platform="douyin",
                content_id="c1",
                comment_id="m1",
                text="这套装备不错，收藏了",
                like_count=12,
                ip_location="广东",
                publish_time=1730000100,
                author_name="山野",
            ),
            CommentItem(
                platform="douyin",
                content_id="c1",
                comment_id="m1-r1",
                parent_id="m1",
                is_reply=1,
                text="同款路过",
                like_count=3,
                ip_location="浙江",
                publish_time=1730000200,
                author_name="小鹿",
            ),
        ],
        task_id,
    )


def test_build_rows_maps_fields(temp_db):
    task_id = db.create_task("douyin", "露营", {})
    seed(task_id)

    rows = exporters.build_rows(task_id)
    assert len(rows) == 2
    row = next(r for r in rows if r["comment_id"] == "m1")
    assert row["platform_label"] == "抖音"
    assert row["keyword"] == "露营"
    assert row["content_title"] == "周末露营装备清单"
    assert row["is_reply_label"] == "主评论"
    assert row["publish_time_label"].startswith("2024-10-")
    reply = next(r for r in rows if r["comment_id"] == "m1-r1")
    assert reply["is_reply_label"] == "回复"
    assert reply["parent_id"] == "m1"


def test_csv_has_bom_and_all_columns(temp_db):
    task_id = db.create_task("douyin", "露营", {})
    seed(task_id)
    rows = exporters.build_rows(task_id)

    path = temp_db / "out.csv"
    exporters.write_csv(rows, path)

    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    with path.open(encoding="utf-8-sig", newline="") as fh:
        table = list(csv.reader(fh))
    assert table[0] == [title for _, title, _ in exporters.COLUMNS]
    assert len(table) == 3
    assert all(len(line) == len(exporters.COLUMNS) for line in table)


def test_xlsx_roundtrip(temp_db):
    task_id = db.create_task("xhs", "露营", {})
    seed(task_id)
    rows = exporters.build_rows(task_id)

    path = temp_db / "out.xlsx"
    exporters.write_xlsx(rows, path)

    wb = load_workbook(path)
    ws = wb["评论"]
    assert ws.cell(row=1, column=1).value == "平台"
    assert ws.max_row == 3
    texts = [ws.cell(row=r, column=11).value for r in (2, 3)]
    assert "这套装备不错，收藏了" in texts


def test_export_task_writes_into_data_dir(temp_db):
    task_id = db.create_task("douyin", "露营", {})
    seed(task_id)

    path = exporters.export_task(task_id, "csv")
    assert path.exists()
    assert path.suffix == ".csv"
    assert path.parent.name == "exports"
