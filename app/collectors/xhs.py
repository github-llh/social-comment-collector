"""小红书：关键词搜索 → 笔记 → 评论区（含接口内嵌回复）。

关键点：
1. 笔记详情页必须带上搜索结果返回的 `xsec_token`，否则是「当前笔记暂时无法浏览」。
2. 未登录时搜索页是完整登录墙，页面不发 `search/notes` 请求——必须先把登录态做对。
3. 搜索同时走 XHR 与 DOM 两条路：XHR 字段全，DOM 兜底防接口改版。
"""
from __future__ import annotations

import random
import re
import time
from typing import Any
from urllib.parse import quote, urlencode

from playwright.sync_api import Error as PlaywrightError

from .. import db, dom, parsers
from ..models import CommentItem, ContentItem
from .base import BaseCollector, BlockedError, CollectorError, LoginRequiredError, StoppedError

SORT_MAP = {"general": "general", "latest": "time_descending", "hot": "popularity_descending"}

# 不绑版本号：实测评论接口已经从 v1 升到 v2，写死版本会一条都拦不到
SEARCH_API = "/search/notes"
COMMENT_MARK = "/comment/page"

CARD_COUNT_JS = """() => document.querySelectorAll('section.note-item').length"""

SCROLL_SEARCH_JS = """
() => {
  window.scrollTo(0, document.documentElement.scrollHeight);
  let best = null, bestHeight = 0;
  for (const el of document.querySelectorAll('div, section, main')) {
    if (el.clientHeight > 200 && el.scrollHeight > el.clientHeight + 40 && el.scrollHeight > bestHeight) {
      bestHeight = el.scrollHeight; best = el;
    }
  }
  if (best) best.scrollTop = best.scrollHeight;
  return bestHeight || document.documentElement.scrollHeight;
}
"""

COMMENT_COUNT_JS = """() => document.querySelectorAll('.comment-item').length"""

# 「展开 10 条回复」这类按钮：点了才会把二级评论塞进 DOM
EXPAND_RE = re.compile(r"^展开\s*\d+\s*条回复$")

SCROLL_NOTE_JS = """
() => {
  const sc = document.querySelector('.note-scroller');
  if (sc) sc.scrollTop = sc.scrollHeight;
  const list = document.querySelector('.comment-list, .comments-container');
  if (list) list.scrollTop = list.scrollHeight;
  window.scrollTo(0, document.documentElement.scrollHeight);
  return document.documentElement.scrollHeight;
}
"""


def _is_comment_api(url: str) -> bool:
    return COMMENT_MARK in url and "/sub/page" not in url


class XhsCollector(BaseCollector):
    platform = "xhs"

    # ------------------------------------------------------------ 入口

    def run(self) -> dict[str, Any]:
        self.ensure_login()
        keyword = self.task.keyword
        self.emit("log", {"message": f"开始检索「{keyword}」"})

        contents = self.search()
        if not contents:
            raise CollectorError("搜索没有拿到任何笔记，请确认登录态有效或换个关键词")

        limit = self.task.max_contents or len(contents)
        contents = contents[:limit]
        self.stats["contents"] = len(contents)
        db.upsert_contents(contents, self.task.id)
        self.emit("search_done", {"contents": len(contents), "keyword": keyword})

        done_ids = set((self.task.checkpoint or {}).get("done_content_ids") or [])
        consecutive_failures = 0
        for index, content in enumerate(contents, 1):
            self.check_stop()
            if content.content_id in done_ids:
                self.emit("log", {"message": f"跳过已完成内容：{content.content_id}"})
                continue
            self.emit("progress", {
                "index": index, "total": len(contents),
                "content_id": content.content_id, "title": content.title[:40],
            })
            try:
                comments = self.collect_comments(content, self.task.max_comments)
            except (StoppedError, BlockedError, LoginRequiredError):
                raise
            except Exception as exc:
                consecutive_failures += 1
                self.stats["errors"].append({
                    "content_id": content.content_id,
                    "error": f"{type(exc).__name__}: {exc}",
                })
                self.emit("content_error", {"content_id": content.content_id, "error": str(exc)})
                if consecutive_failures >= 3:
                    raise CollectorError(
                        f"连续 {consecutive_failures} 篇笔记采集失败，已中止：{exc}"
                    ) from exc
                continue

            consecutive_failures = 0
            if comments:
                db.upsert_comments(comments, self.task.id)
                self.stats["comments"] += len(comments)
            self.emit("content_done", {
                "index": index, "total": len(contents),
                "content_id": content.content_id, "comments": len(comments),
                "total_comments": self.stats["comments"],
            })
            self.gap()

        return self.stats

    # ------------------------------------------------------------ 搜索（XHR + DOM）

    def search(self) -> list[ContentItem]:
        params = {
            "keyword": self.task.keyword,
            "source": "web_search_result_notes",
            "sort": SORT_MAP.get(str(self.task.params.get("sort") or "general"), "general"),
            "type": "51",
        }
        url = f"https://www.xiaohongshu.com/search_result?{urlencode(params, quote_via=quote)}"
        limit = self.task.max_contents or self.settings.max_contents

        page = self.new_page()
        by_id: dict[str, ContentItem] = {}
        state = {"error": "", "login": False}

        def on_payload(payload: Any) -> None:
            if parsers.xhs_ok(payload):
                return
            code = str(parsers.as_dict(payload).get("code"))
            state["error"] = parsers.api_error_message(payload) or f"搜索接口返回 code={code}"
            if code == "-104":
                state["login"] = True

        def take(items: list[ContentItem]) -> int:
            fresh = 0
            for item in items:
                if not item.content_id:
                    continue
                exist = by_id.get(item.content_id)
                if exist is None:
                    by_id[item.content_id] = item
                    fresh += 1
                else:
                    # XHR 的字段更全：补 token / 计数，DOM 的标题为空时也补
                    if not exist.xsec_token and item.xsec_token:
                        exist.xsec_token = item.xsec_token
                        exist.url = item.url
                    exist.title = exist.title or item.title
                    exist.author_name = exist.author_name or item.author_name
                    exist.like_count = exist.like_count or item.like_count
                    exist.comment_count = exist.comment_count or item.comment_count
            return fresh

        def pull(bucket: list[Any]) -> int:
            fresh = take(self.drain(bucket, set(), parsers.parse_xhs_search, key=lambda it: it.content_id,
                                    on_payload=on_payload))
            return fresh

        def pull_dom() -> int:
            try:
                cards = page.evaluate(dom.XHS_SEARCH_JS)
            except PlaywrightError:
                return 0
            return take(dom.parse_xhs_cards(cards))

        try:
            with self.catching(page, lambda u: SEARCH_API in u) as bucket:
                page.goto(url, wait_until="domcontentloaded")
                self.polite()

                # 登录墙要早发现：未登录时页面只有登录框，等多久都不会有结果
                if not self.wait_for(page, CARD_COUNT_JS, timeout=3) and not bucket:
                    kind = self.browser.detect_block(page)
                    if kind == "login_required":
                        raise LoginRequiredError(
                            "小红书要求登录后才能查看搜索结果，请先扫码登录再重试"
                        )

                ready = self.wait_for(page, CARD_COUNT_JS, timeout=25)
                if not ready and not bucket:
                    kind = self.browser.detect_block(page)
                    if kind == "login_required":
                        raise LoginRequiredError(
                            "小红书要求登录后才能查看搜索结果，请先扫码登录再重试"
                        )
                    if state["login"]:
                        raise LoginRequiredError(f"小红书登录态失效：{state['error']}")
                    raise CollectorError(
                        "小红书搜索页没有渲染出笔记（可能是登录态失效或被限流）。"
                        f"页面文本：{self.page_text(page)[:160]}"
                    )

                pull(bucket)
                pull_dom()
                self.emit("log", {"message": f"首屏已拿到 {len(by_id)} 条"})

                idle = 0
                for _ in range(60):
                    self.check_stop()
                    if len(by_id) >= limit:
                        break
                    before = len(by_id)
                    self.scroll(page, SCROLL_SEARCH_JS)
                    time.sleep(random.uniform(1.0, 1.8))
                    self.guard(page)
                    pull(bucket)
                    pull_dom()
                    if len(by_id) > before:
                        idle = 0
                    else:
                        idle += 1
                        if idle >= 3:
                            break

                pull(bucket)
        finally:
            page.close()

        return list(by_id.values())

    def expand_replies(self, page: Any, max_clicks: int = 5) -> int:
        clicked = 0
        for _ in range(max_clicks):
            try:
                locator = page.get_by_text(EXPAND_RE)
                if locator.count() == 0:
                    break
                locator.first.click(timeout=1500)
            except PlaywrightError:
                break
            clicked += 1
            time.sleep(0.7)
        return clicked

    # ------------------------------------------------------------ 评论

    def collect_comments(self, content: ContentItem, limit: int) -> list[CommentItem]:
        if not content.xsec_token:
            self.emit("log", {
                "message": f"{content.content_id} 缺少 xsec_token，尝试直接打开详情页",
            })

        limit = limit or self.settings.max_comments
        page = self.new_page()
        api_items: list[CommentItem] = []
        dom_items: list[CommentItem] = []
        seen_api: set[str] = set()
        state = {"error": "", "login": False}

        def parse(payload: Any) -> list[CommentItem]:
            return parsers.parse_xhs_comments(payload, content.content_id)

        def on_payload(payload: Any) -> None:
            if not parsers.xhs_ok(payload):
                code = str(parsers.as_dict(payload).get("code"))
                state["error"] = parsers.api_error_message(payload) or f"评论接口错误 code={code}"
                if code in ("-104", "-100"):
                    state["login"] = True

        def pull_api(bucket: list[Any]) -> int:
            fresh = self.drain(bucket, seen_api, parse,
                               key=lambda it: it.comment_id, on_payload=on_payload)
            api_items.extend(fresh)
            return len(fresh)

        def pull_dom() -> int:
            try:
                rows = page.evaluate(dom.XHS_COMMENT_JS)
            except PlaywrightError:
                return 0
            parsed = dom.parse_comment_rows(rows, "xhs", content.content_id)
            known = {item.comment_id for item in dom_items}
            added = [item for item in parsed if item.comment_id not in known]
            dom_items.extend(added)
            return len(added)

        def check_state() -> None:
            if state["login"]:
                raise LoginRequiredError(f"小红书登录态失效：{state['error']}")

        try:
            with self.catching(page, _is_comment_api) as bucket:
                page.goto(content.url, wait_until="domcontentloaded")
                self.polite()
                self.guard(page)

                title = (page.title() or "").strip()
                if "页面不存在" in title or "暂时无法浏览" in title:
                    raise CollectorError("笔记详情页无法浏览（xsec_token 可能已过期）")

                # 首屏评论是服务端渲染的，不发请求，必须从 DOM 取
                deadline = time.time() + 12
                while not bucket and time.time() < deadline:
                    self.check_stop()
                    time.sleep(0.5)
                pull_api(bucket)
                pull_dom()
                check_state()
                if state["error"] and not (api_items or dom_items):
                    raise CollectorError(f"评论接口错误：{state['error']}")

                idle = 0
                for _ in range(120):
                    self.check_stop()
                    if len(api_items) + len(dom_items) >= limit:
                        break
                    before_total = len(api_items) + len(dom_items)
                    try:
                        before_dom = page.evaluate(COMMENT_COUNT_JS)
                    except PlaywrightError:
                        before_dom = 0

                    self.scroll(page, SCROLL_NOTE_JS)
                    grew = self.wait_growth(page, COMMENT_COUNT_JS, before_dom, timeout=4.0)
                    pull_api(bucket)
                    added = pull_dom()
                    self.guard(page)
                    check_state()

                    if grew or added or len(api_items) + len(dom_items) > before_total:
                        idle = 0
                        continue

                    # 一级评论滚完了，还有「展开 N 条回复」没点
                    if len(api_items) + len(dom_items) < limit:
                        if self.expand_replies(page) > 0:
                            pull_dom()
                            idle = 0
                            continue

                    idle += 1
                    if idle >= 3:
                        break
        except PlaywrightError as exc:
            raise CollectorError(f"打开笔记页失败：{exc}") from exc
        finally:
            page.close()

        return dom.merge_comment_sources(api_items, dom_items, limit)
