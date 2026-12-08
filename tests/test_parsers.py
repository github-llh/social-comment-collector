from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import parsers

FIXTURES = Path(__file__).parent / "fixtures"


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text("utf-8"))


# ---------------------------------------------------------------- 基础转换


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.2万", 12000),
        ("2.5w", 25000),
        ("10+", 10),
        ("1,234", 1234),
        ("890", 890),
        (88, 88),
        (None, 0),
        ("", 0),
        ("abc", 0),
        ("-3", 0),
    ],
)
def test_parse_count(raw, expected):
    assert parsers.parse_count(raw) == expected


def test_to_seconds_normalizes_millis():
    assert parsers.to_seconds(1730000000) == 1730000000
    assert parsers.to_seconds(1730000000000) == 1730000000
    assert parsers.to_seconds("1730000000000") == 1730000000
    assert parsers.to_seconds(None) == 0
    assert parsers.to_seconds("") == 0


# ---------------------------------------------------------------- 抖音


def test_parse_douyin_search_skips_non_video_entries():
    items = parsers.parse_douyin_search(load("douyin_search.json"))

    assert len(items) == 2
    first = items[0]
    assert first.platform == "douyin"
    assert first.content_id == "7300000000000000001"
    assert first.author_name == "阿野"
    assert first.like_count == 1234
    assert first.comment_count == 56
    assert first.url == "https://www.douyin.com/video/7300000000000000001"


@pytest.mark.parametrize("payload", [None, {}, {"data": "nope"}, {"data": [None, 1, "x"]}])
def test_parse_douyin_search_tolerates_garbage(payload):
    assert parsers.parse_douyin_search(payload) == []


def test_parse_douyin_comments_includes_inline_replies():
    items = parsers.parse_douyin_comments(load("douyin_comments.json"), "7300000000000000001")

    assert len(items) == 3
    main, reply, second = items
    assert main.comment_id == "c001"
    assert main.is_reply == 0
    assert main.parent_id == ""
    assert main.sub_count == 2
    assert main.ip_location == "广东"
    assert reply.comment_id == "c001-r1"
    assert reply.parent_id == "c001"
    assert reply.is_reply == 1
    assert reply.author_name == "小鹿"
    assert second.comment_id == "c002"
    assert second.sub_count == 0


def test_douyin_has_more():
    assert parsers.douyin_has_more({"has_more": 1}) is True
    assert parsers.douyin_has_more({"has_more": 0}) is False
    assert parsers.douyin_has_more({}) is False


# ---------------------------------------------------------------- 小红书


def test_parse_xhs_search_builds_tokenized_url():
    items = parsers.parse_xhs_search(load("xhs_search.json"))

    assert len(items) == 2
    first = items[0]
    assert first.platform == "xhs"
    assert first.content_id == "66f0000000000001"
    assert first.xsec_token == "ABtoken123"
    assert "xsec_token=ABtoken123" in first.url
    assert first.like_count == 12000
    assert first.comment_count == 56
    assert first.publish_time == 1730000000
    assert first.author_name == "露营的猫"


def test_parse_xhs_comments_includes_sub_comments():
    items = parsers.parse_xhs_comments(load("xhs_comments.json"), "66f0000000000001")

    assert len(items) == 3
    main, reply, second = items
    assert main.comment_id == "x1"
    assert main.sub_count == 1
    assert main.like_count == 23
    assert reply.parent_id == "x1"
    assert reply.is_reply == 1
    assert second.comment_id == "x2"


def test_xhs_ok_and_error_message():
    assert parsers.xhs_ok({"code": 0}) is True
    assert parsers.xhs_ok({}) is True
    assert parsers.xhs_ok({"code": -104, "msg": "登录已过期"}) is False
    assert parsers.api_error_message({"code": -104, "msg": "登录已过期"}) == "登录已过期"


def test_xhs_note_url_without_token_stays_valid():
    assert parsers.xhs_note_url("abc") == "https://www.xiaohongshu.com/explore/abc"
