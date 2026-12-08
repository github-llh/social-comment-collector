from __future__ import annotations

from app import db
from app.models import CommentItem, ContentItem


def make_content(content_id: str = "c1", platform: str = "douyin") -> ContentItem:
    return ContentItem(
        platform=platform,
        content_id=content_id,
        title="露营装备",
        author_name="阿野",
        url=f"https://www.douyin.com/video/{content_id}",
        like_count=10,
        comment_count=2,
    )


def make_comment(comment_id: str, content_id: str = "c1", text: str = "好看", **kw) -> CommentItem:
    return CommentItem(
        platform=kw.get("platform", "douyin"),
        content_id=content_id,
        comment_id=comment_id,
        text=text,
        author_name=kw.get("author_name", "路人"),
        like_count=kw.get("like_count", 0),
        ip_location=kw.get("ip_location", "广东"),
        is_reply=kw.get("is_reply", 0),
        parent_id=kw.get("parent_id", ""),
    )


def test_create_and_read_task(temp_db):
    task_id = db.create_task("douyin", "露营", {"max_contents": 5, "max_comments": 20})
    task = db.get_task(task_id)

    assert task is not None
    assert task.platform == "douyin"
    assert task.keyword == "露营"
    assert task.max_contents == 5
    assert task.max_comments == 20
    assert task.status == "queued"


def test_update_task_ignores_unknown_fields(temp_db):
    task_id = db.create_task("xhs", "露营", {})
    db.update_task(task_id, status="running", bogus="忽略")
    assert db.get_task(task_id).status == "running"


def test_upsert_contents_is_idempotent(temp_db):
    task_id = db.create_task("douyin", "露营", {})
    db.upsert_contents([make_content("c1")], task_id)
    db.upsert_contents([make_content("c1"), make_content("c2")], task_id)

    assert db.task_counts(task_id)["contents"] == 2
    assert len(db.list_contents(task_id)) == 2


def test_upsert_comments_is_idempotent(temp_db):
    task_id = db.create_task("douyin", "露营", {})
    db.upsert_comments([make_comment("m1")], task_id)
    db.upsert_comments([make_comment("m1", text="改过的内容"), make_comment("m2")], task_id)

    assert db.task_counts(task_id)["comments"] == 2
    rows = db.all_comments_for_task(task_id)
    m1 = next(r for r in rows if r["comment_id"] == "m1")
    assert m1["text"] == "改过的内容"


def test_query_comments_filters_and_paginates(temp_db):
    task_id = db.create_task("douyin", "露营", {})
    db.upsert_contents([make_content("c1")], task_id)
    db.upsert_comments(
        [
            make_comment("m1", text="这套装备真不错", like_count=30),
            make_comment("m2", text="求链接", like_count=5),
            make_comment("m3", text="装备清单收下了", like_count=9),
        ],
        task_id,
    )

    page = db.query_comments(task_id=task_id, q="装备", page=1, size=1)
    assert page["total"] == 2
    assert len(page["items"]) == 1
    assert page["items"][0]["like_count"] == 30  # 按点赞降序

    second = db.query_comments(task_id=task_id, q="装备", page=2, size=1)
    assert second["items"][0]["comment_id"] == "m3"

    none = db.query_comments(task_id=task_id, q="不存在的词")
    assert none["total"] == 0


def test_pending_task_ids_tracks_unfinished(temp_db):
    done = db.create_task("douyin", "a", {})
    running = db.create_task("douyin", "b", {})
    db.update_task(done, status="done")
    db.update_task(running, status="running")

    assert db.pending_task_ids() == [running]


def test_grouped_comments_builds_tree(temp_db):
    task_id = db.create_task("xhs", "厦门", {})
    db.upsert_contents([make_content("c1", platform="xhs"), make_content("c2", platform="xhs")], task_id)
    db.upsert_comments(
        [
            make_comment("m1", content_id="c1", text="主楼一", like_count=9, platform="xhs"),
            make_comment("m2", content_id="c1", text="主楼二", like_count=3, platform="xhs"),
            make_comment("r1", content_id="c1", text="回复一", parent_id="m1", is_reply=1, platform="xhs"),
            make_comment("r2", content_id="c1", text="回复二", parent_id="m1", is_reply=1, platform="xhs"),
        ],
        task_id,
    )

    result = db.grouped_comments(task_id, page=1, size=5)
    assert result["total"] == 1  # c2 没有评论，不占分页
    group = result["groups"][0]
    assert group["content"]["content_id"] == "c1"
    mains = group["comments"]
    assert [m["comment_id"] for m in mains] == ["m1", "m2"]  # 点赞降序
    assert len(mains[0]["replies"]) == 2
    assert mains[0]["replies"][0]["comment_id"] == "r1"
    assert mains[1]["replies"] == []


def test_grouped_comments_search_keeps_parent(temp_db):
    task_id = db.create_task("xhs", "厦门", {})
    db.upsert_contents([make_content("c1", platform="xhs")], task_id)
    db.upsert_comments(
        [
            make_comment("m1", content_id="c1", text="厦门真的很好", platform="xhs"),
            make_comment("r1", content_id="c1", text="同意，鼓浪屿", parent_id="m1", is_reply=1, platform="xhs"),
            make_comment("m2", content_id="c1", text="无关内容", platform="xhs"),
        ],
        task_id,
    )

    result = db.grouped_comments(task_id, q="鼓浪屿")
    group = result["groups"][0]
    assert len(group["comments"]) == 1
    assert group["comments"][0]["comment_id"] == "m1"      # 父评论保留作上下文
    assert [r["comment_id"] for r in group["comments"][0]["replies"]] == ["r1"]
