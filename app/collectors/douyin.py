"""抖音：关键词搜索 → 视频 → 评论区（含接口内嵌回复）。

搜索走 DOM：抖音把结果服务端渲染进 `[data-e2e="scroll-list"]`，页面不发
`general/search/single` 的 XHR；评论仍走响应拦截，拦不到时用 DOM 文本兜底。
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

SORT_MAP = {"general": "0", "latest": "1", "hot": "2"}
TIME_MAP = {"all": "0", "day": "1", "week": "7", "half_year": "180"}

SEARCH_API = "/general/search/single/"
# 不绑版本号：接口升级过一次版本，写死 v1 会直接拦不到
COMMENT_MARK = "/comment/list/"

CARD_COUNT_JS = """() => document.querySelectorAll('[data-e2e="scroll-list"] li a[href*="/video/"]').length"""
COMMENT_COUNT_JS = """() => document.querySelectorAll('[data-e2e="comment-item"]').length"""

SCROLL_SEARCH_JS = """
() => {
  window.scrollTo(0, document.documentElement.scrollHeight);
  const list = document.querySelector('[data-e2e="scroll-list"]');
  if (list) {
    let p = list.parentElement;
    while (p && p.scrollHeight <= p.clientHeight + 20) p = p.parentElement;
    if (p) p.scrollTop = p.scrollHeight;
  }
  return document.documentElement.scrollHeight;
}
"""

# 实测：评论区自己的容器不可滚（scrollHeight == clientHeight），
# 真正驱动懒加载的是整个详情页的外层滚动容器。
SCROLL_COMMENTS_JS = """
() => {
  const el = document.querySelector('.route-scroll-container');
  if (el) { el.scrollTop = el.scrollHeight; return 1; }
  const list = document.querySelector('[data-e2e="comment-list"]');
  if (list) list.scrollTop = list.scrollHeight;
  window.scrollTo(0, document.documentElement.scrollHeight);
  return 0;
}
"""

EXPAND_RE = re.compile(r"^展开\s*\d+\s*条回复$")


def _is_comment_api(url: str) -> bool:
    return COMMENT_MARK in url and "/reply/" not in url


class DouyinCollector(BaseCollector):
    platform = "douyin"

    # ------------------------------------------------------------ 入口

    def run(self) -> dict[str, Any]:
        self.ensure_login()
        keyword = self.task.keyword
        self.emit("log", {"message": f"开始检索「{keyword}」"})

        contents = self.search()
        if not contents:
            raise CollectorError("搜索没有拿到任何视频，请确认登录态有效或换个关键词")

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
            except Exception as exc:  # 单条内容失败不中断整体任务
                consecutive_failures += 1
                self.stats["errors"].append({
                    "content_id": content.content_id,
                    "error": f"{type(exc).__name__}: {exc}",
                })
                self.emit("content_error", {
                    "content_id": content.content_id, "error": str(exc),
                })
                if consecutive_failures >= 3:
                    raise CollectorError(
                        f"连续 {consecutive_failures} 个视频采集失败，已中止：{exc}"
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

    # ------------------------------------------------------------ 搜索（DOM 为主）

    def search(self) -> list[ContentItem]:
        params = {
            "type": "video",
            "sort_type": SORT_MAP.get(str(self.task.params.get("sort") or "general"), "0"),
            "publish_time": TIME_MAP.get(str(self.task.params.get("time_range") or "all"), "0"),
        }
        url = f"https://www.douyin.com/search/{quote(self.task.keyword, safe='')}?{urlencode(params)}"
        limit = self.task.max_contents or self.settings.max_contents

        page = self.new_page()
        seen: set[str] = set()
        collected: list[ContentItem] = []

        try:
            with self.catching(page, lambda u: SEARCH_API in u) as bucket:
                # 直接深链到搜索页会命中「验证码中间页」，先访问首页让站点建立正常会话
                page.goto("https://www.douyin.com/", wait_until="domcontentloaded")
                time.sleep(random.uniform(2.5, 4.0))
                page.goto(url, wait_until="domcontentloaded")
                self.polite()

                # 抖音搜索结果是 SSR 的，等卡片真正渲染出来（骨架 li 不算）
                if not self.wait_for(page, CARD_COUNT_JS, timeout=25):
                    self.guard(page)
                    state = self.page_text(page)
                    if not state.strip():
                        raise CollectorError("抖音搜索页是空页面，可能被风控或网络异常")
                    raise CollectorError(
                        "抖音搜索页没有渲染出结果卡片（多半是登录态失效）。"
                        f"页面文本：{state[:160]}"
                    )
                self.guard(page)

                self.pull_cards(page, seen, collected)
                self.pull_xhr(bucket, seen, collected)
                self.emit("log", {"message": f"首屏已拿到 {len(collected)} 条"})

                idle = 0
                for _ in range(60):
                    self.check_stop()
                    if len(collected) >= limit:
                        break
                    before = len(collected)
                    self.scroll(page, SCROLL_SEARCH_JS)
                    time.sleep(random.uniform(1.0, 1.8))
                    self.guard(page)
                    self.pull_cards(page, seen, collected)
                    self.pull_xhr(bucket, seen, collected)
                    if len(collected) > before:
                        idle = 0
                    else:
                        idle += 1
                        if idle >= 3:
                            break
        finally:
            page.close()

        return collected

    def pull_cards(self, page: Any, seen: set[str], collected: list[ContentItem]) -> int:
        try:
            cards = page.evaluate(dom.DOUYIN_SEARCH_JS)
        except PlaywrightError:
            return 0
        fresh = 0
        for item in dom.parse_douyin_cards(cards):
            if not item.content_id or item.content_id in seen:
                continue
            seen.add(item.content_id)
            collected.append(item)
            fresh += 1
        return fresh

    def pull_xhr(self, bucket: list[Any], seen: set[str], collected: list[ContentItem]) -> int:
        fresh = self.drain(bucket, seen, parsers.parse_douyin_search, key=lambda it: it.content_id)
        collected.extend(fresh)
        return len(fresh)

    # ------------------------------------------------------------ 评论

    def expand_replies(self, page: Any, max_clicks: int = 5) -> int:
        """点「展开 N 条回复」，让页面自己去请求楼中楼（直接调接口会触发验证码）。"""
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

    def collect_comments(self, content: ContentItem, limit: int) -> list[CommentItem]:
        limit = limit or self.settings.max_comments
        page = self.new_page()
        api_items: list[CommentItem] = []
        dom_items: list[CommentItem] = []
        seen_api: set[str] = set()
        state = {"error": ""}

        def parse(payload: Any) -> list[CommentItem]:
            return parsers.parse_douyin_comments(payload, content.content_id)

        def on_payload(payload: Any) -> None:
            body = parsers.as_dict(payload)
            if int(body.get("status_code") or 0) != 0:
                state["error"] = parsers.api_error_message(payload) or "评论接口返回非 0 状态码"

        def pull_api(bucket: list[Any]) -> int:
            fresh = self.drain(bucket, seen_api, parse,
                               key=lambda it: it.comment_id, on_payload=on_payload)
            api_items.extend(fresh)
            return len(fresh)

        def pull_dom() -> int:
            try:
                rows = page.evaluate(dom.DOUYIN_COMMENT_JS)
            except PlaywrightError:
                return 0
            parsed = dom.parse_comment_rows(rows, "douyin", content.content_id)
            known = {item.comment_id for item in dom_items}
            added = [item for item in parsed if item.comment_id not in known]
            dom_items.extend(added)
            return len(added)

        def total() -> int:
            return len(api_items) + len(dom_items)

        try:
            with self.catching(page, _is_comment_api) as bucket:
                page.goto(content.url, wait_until="domcontentloaded")
                self.polite()

                deadline = time.time() + 12
                while not bucket and time.time() < deadline:
                    self.check_stop()
                    time.sleep(0.5)
                pull_api(bucket)
                pull_dom()
                if state["error"] and total() == 0:
                    raise CollectorError(f"评论接口错误：{state['error']}")

                idle = 0
                for _ in range(150):
                    self.check_stop()
                    if total() >= limit:
                        break
                    before = total()

                    self.scroll(page, SCROLL_COMMENTS_JS)
                    time.sleep(1.2)
                    pull_api(bucket)
                    pull_dom()
                    self.guard(page)

                    if total() > before:
                        idle = 0
                        continue
                    if total() < limit and self.expand_replies(page) > 0:
                        pull_dom()
                        idle = 0
                        continue
                    idle += 1
                    if idle >= 3:
                        break
        except PlaywrightError as exc:
            raise CollectorError(f"打开视频页失败：{exc}") from exc
        finally:
            page.close()

        return dom.merge_comment_sources(api_items, dom_items, limit)
