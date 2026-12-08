from __future__ import annotations

import pytest

from app import dom


# ---------------------------------------------------------------- 抖音卡片


def test_parse_douyin_cards_basic():
    cards = [
        {
            "href": "/video/7300000000000000001",
            "alt": "周末露营装备清单",
            "texts": ["周末露营装备清单", "@", "阿野", "1.2万", "02:31"],
        },
        {
            "href": "https://www.douyin.com/video/7300000000000000002?previous_page=search",
            "alt": "",
            "texts": ["三天两夜徒步露营", "4702"],
        },
    ]
    items = dom.parse_douyin_cards(cards)

    assert len(items) == 2
    first = items[0]
    assert first.content_id == "7300000000000000001"
    assert first.title == "周末露营装备清单"
    assert first.author_name == "阿野"
    assert first.like_count == 12000
    assert first.url == "https://www.douyin.com/video/7300000000000000001"

    second = items[1]
    assert second.content_id == "7300000000000000002"
    assert second.title == "三天两夜徒步露营"
    assert second.like_count == 4702


def test_parse_douyin_cards_ignores_non_video_links():
    cards = [
        {"href": "/search?type=user", "alt": "某用户", "texts": ["某用户"]},
        {"href": "https://www.douyin.com/live/123", "alt": "直播", "texts": ["直播"]},
    ]
    assert dom.parse_douyin_cards(cards) == []


def test_parse_douyin_cards_never_uses_count_as_title():
    cards = [{"href": "/video/7300000000000000009", "alt": "", "texts": ["02:31", "1.2万"]}]
    items = dom.parse_douyin_cards(cards)
    assert items[0].title == ""


@pytest.mark.parametrize("payload", [None, {}, [], [None, 1, "x"]])
def test_parse_douyin_cards_tolerates_garbage(payload):
    assert dom.parse_douyin_cards(payload) == []


# ---------------------------------------------------------------- 小红书卡片


def test_parse_xhs_cards_extracts_token():
    cards = [
        {
            "href": "/explore/66f0000000000001?xsec_token=AB123&xsec_source=pc_search",
            "title": "秋日露营攻略",
            "author": "露营的猫",
            "likes": "1.2万",
        }
    ]
    items = dom.parse_xhs_cards(cards)

    assert len(items) == 1
    item = items[0]
    assert item.content_id == "66f0000000000001"
    assert item.xsec_token == "AB123"
    assert item.url == (
        "https://www.xiaohongshu.com/explore/66f0000000000001"
        "?xsec_token=AB123&xsec_source=pc_search"
    )
    assert item.like_count == 12000


def test_parse_xhs_cards_without_token_still_valid():
    cards = [{"href": "/explore/66f0000000000002", "title": "无 token", "author": "", "likes": ""}]
    item = dom.parse_xhs_cards(cards)[0]
    assert item.xsec_token == ""
    assert item.url == "https://www.xiaohongshu.com/explore/66f0000000000002"


# ---------------------------------------------------------------- 评论兜底


def test_dom_comment_fingerprint_is_stable_and_content_derived():
    rows = [{"text": "山野\n这套装备不错\n广东 3小时前", "alt": "山野"}]
    first = dom.parse_douyin_dom_comments(rows, "c1")
    second = dom.parse_douyin_dom_comments(rows, "c1")

    assert first[0].text == "这套装备不错"
    assert first[0].author_name == "山野"
    assert first[0].comment_id == second[0].comment_id
    assert first[0].comment_id.startswith("c1:dom:")

    other = dom.parse_douyin_dom_comments(rows, "c2")
    assert other[0].comment_id != first[0].comment_id


def test_dom_comment_skips_single_line_rows():
    rows = [{"text": "只有一行", "alt": ""}, {"text": "", "alt": ""}]
    assert dom.parse_douyin_dom_comments(rows, "c1") == []


def test_xhs_dom_comments_parse():
    rows = [{"text": "小满\n收藏了，周末就去\n北京", "alt": "小满"}]
    item = dom.parse_xhs_dom_comments(rows, "n1")[0]
    assert item.text == "收藏了，周末就去"
    assert item.platform == "xhs"


def test_parse_comment_rows_builds_parent_child():
    rows = [
        {"text": "井博染\n正文一\n置顶评论\n09-11福建\n40\n回复", "sub": False},
        {"text": "喜东东xixi\n作者\n回复内容\n09-11福建\n530\n回复", "sub": True},
        {"text": "momo\n正文二\n2026-08-12\n5", "sub": False},
    ]
    items = dom.parse_comment_rows(rows, "xhs", "n1")

    assert len(items) == 3
    main = items[0]
    assert main.text == "正文一"
    assert main.author_name == "井博染"
    assert main.like_count == 40
    assert main.ip_location == "福建"
    assert main.is_reply == 0
    assert main.publish_time > 0

    reply = items[1]
    assert reply.is_reply == 1
    assert reply.parent_id == main.comment_id
    assert reply.text == "回复内容"

    assert items[2].is_reply == 0


def test_merge_prefers_api_and_dedupes():
    from app.models import CommentItem

    api = [CommentItem(platform="xhs", content_id="n1", comment_id="a1",
                       text="同一条", author_name="甲", like_count=3)]
    dom_items = [
        CommentItem(platform="xhs", content_id="n1", comment_id="d1",
                    text="同一条", author_name="甲"),
        CommentItem(platform="xhs", content_id="n1", comment_id="d2",
                    text="只有 DOM", author_name="乙"),
    ]

    merged = dom.merge_comment_sources(api, dom_items, 10)
    assert [m.comment_id for m in merged] == ["a1", "d2"]


def test_parse_douyin_rows_structured():
    rows = [
        {"author": "人生赢家2.0", "text": "大部分讲得不错", "meta": "2周前·福建", "likes": "61", "sub": False},
        {"author": "诚诚", "text": "@某人 打卡热门地", "meta": "6小时前·河南", "likes": "0", "sub": True},
        {"author": "水蓝蓝", "text": "考虑康莱德", "meta": "1天前·广东", "likes": "3", "sub": False},
    ]
    items = dom.parse_douyin_rows(rows, "v1")

    assert len(items) == 3
    main, reply, second = items
    assert main.author_name == "人生赢家2.0"
    assert main.like_count == 61
    assert main.ip_location == "福建"
    assert main.is_reply == 0
    assert reply.is_reply == 1
    assert reply.parent_id == main.comment_id
    assert second.is_reply == 0


def test_parse_douyin_rows_skips_incomplete_rows():
    assert dom.parse_douyin_rows([{"author": "", "text": "x"}], "v1") == []
    assert dom.parse_douyin_rows([{"author": "a", "text": ""}], "v1") == []
    assert dom.parse_douyin_rows(None, "v1") == []


def test_unify_comment_ids_repoints_children():
    from app.models import CommentItem

    api = [CommentItem(platform="xhs", content_id="n1", comment_id="api-1",
                       text="主楼内容", author_name="甲")]
    dom_items = [
        CommentItem(platform="xhs", content_id="n1", comment_id="dom-1",
                    text="主楼内容", author_name="甲"),
        CommentItem(platform="xhs", content_id="n1", comment_id="dom-2",
                    text="回复内容", author_name="乙", parent_id="dom-1", is_reply=1),
    ]

    _, dom_after = dom.unify_comment_ids(api, dom_items)
    assert dom_after[0].comment_id == "api-1"
    assert dom_after[1].parent_id == "api-1"


def test_unify_comment_ids_keeps_unmatched():
    from app.models import CommentItem

    api = [CommentItem(platform="xhs", content_id="n1", comment_id="a", text="x", author_name="甲")]
    dom_items = [CommentItem(platform="xhs", content_id="n1", comment_id="d", text="y", author_name="乙")]

    _, dom_after = dom.unify_comment_ids(api, dom_items)
    assert dom_after[0].comment_id == "d"
