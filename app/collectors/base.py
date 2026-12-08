"""采集器公共能力：响应拦截、滚动加载、限速、风控与停止检查。"""
from __future__ import annotations

import random
import re
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from playwright.sync_api import Error as PlaywrightError, Page

from ..browser import BrowserManager
from ..config import Settings
from ..models import CollectTask


class CollectorError(RuntimeError):
    """采集失败的统一基类。"""


class LoginRequiredError(CollectorError):
    """平台登录态缺失或已失效。"""


class BlockedError(CollectorError):
    """命中平台风控（验证码 / 滑块）。"""


class StoppedError(CollectorError):
    """用户主动停止任务。"""


# 同时滚动主文档与页面内最大的可滚动容器，两个平台的详情页都能覆盖
# 两个平台的按钮文案一致：「展开 N 条回复」
EXPAND_TEXT_RE = re.compile(r"^展开\s*\d+\s*条回复$")

SCROLL_JS = """
() => {
  window.scrollTo(0, document.documentElement.scrollHeight);
  let best = null, bestHeight = 0;
  const nodes = document.querySelectorAll('div, section, main, article');
  for (const el of nodes) {
    if (el.clientHeight > 200 && el.scrollHeight > el.clientHeight + 50) {
      if (el.scrollHeight > bestHeight) { bestHeight = el.scrollHeight; best = el; }
    }
  }
  if (best) { best.scrollTop = best.scrollHeight; return bestHeight; }
  return document.documentElement.scrollHeight;
}
"""


class ResponseCatcher:
    """旁路读取页面自己发出的接口响应。

    早期版本用 page.route() + route.fetch() 重放请求，实测会破坏页面渲染
    （小红书评论区整块不渲染，DOM 里 0 条评论），因为重放的响应丢了浏览器
    侧依赖的状态。改成只监听 response、不碰请求本身：请求照常由页面发出，
    签名由页面自己算，我们只读一份响应体。
    """

    def __init__(self, page: Page, predicate: Callable[[str], bool], sink: Callable[[Any], None]) -> None:
        self.page = page
        self.predicate = predicate
        self.sink = sink
        self.errors: list[str] = []
        self.hits = 0
        page.on("response", self._handle)

    def _handle(self, response: Any) -> None:
        try:
            if not self.predicate(response.url):
                return
            if response.status >= 400:
                return
            payload = response.json()
        except Exception as exc:
            self.errors.append(f"{type(exc).__name__}: {str(exc)[:120]}")
            return

        self.hits += 1
        try:
            self.sink(payload)
        except Exception as exc:
            self.errors.append(f"sink: {type(exc).__name__}: {exc}")

    def detach(self) -> None:
        try:
            self.page.remove_listener("response", self._handle)
        except PlaywrightError:
            pass


class BaseCollector:
    platform: str = ""

    def __init__(
        self,
        browser: BrowserManager,
        settings: Settings,
        task: CollectTask,
        emit: Callable[[str, dict[str, Any]], None],
        should_stop: Callable[[], bool],
    ) -> None:
        self.browser = browser
        self.settings = settings
        self.task = task
        self.emit = emit
        self.should_stop = should_stop
        self.stats: dict[str, Any] = {"contents": 0, "comments": 0, "errors": []}

    # ------------------------------------------------------------ 流程

    def run(self) -> dict[str, Any]:
        raise NotImplementedError

    def ensure_login(self) -> None:
        if not self.browser.is_logged_in(self.platform):
            raise LoginRequiredError(
                f"{self.platform} 登录态缺失，请先在控制台点「登录」完成扫码"
            )

    def check_stop(self) -> None:
        if self.should_stop():
            raise StoppedError("任务已被手动停止")

    # ------------------------------------------------------------ 节奏

    def polite(self) -> None:
        time.sleep(random.uniform(self.settings.min_delay, self.settings.max_delay))

    def gap(self) -> None:
        base = self.settings.content_gap
        time.sleep(random.uniform(base, base + 1.5))

    # ------------------------------------------------------------ 页面

    def new_page(self) -> Page:
        page = self.browser.page(self.platform)
        return page

    @contextmanager
    def catching(self, page: Page, predicate: Callable[[str], bool]) -> Iterator[list[Any]]:
        bucket: list[Any] = []
        catcher = ResponseCatcher(page, predicate, bucket.append)
        try:
            yield bucket
        finally:
            catcher.detach()

    def guard(self, page: Page) -> None:
        kind = self.browser.detect_block(page)
        if not kind:
            return
        if kind == "login_required":
            raise LoginRequiredError(
                f"{self.platform} 登录态失效：页面要求登录。请重新扫码登录后继续任务"
            )
        self.emit("blocked", {"block": kind, "url": page.url})
        # 只给页面几秒自愈时间；仍被拦就交给任务状态机，让用户处理完点「继续」
        if not self.browser.wait_block_cleared(page, timeout=8):
            raise BlockedError(
                f"命中平台风控（{kind}）。请在弹出的浏览器窗口完成验证，然后点任务上的「继续」"
            )

    def wait_for(self, page: Page, expr_js: str, timeout: float = 20.0, interval: float = 1.0) -> bool:
        """轮询一个页面表达式，直到返回真值或超时。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.check_stop()
            try:
                if page.evaluate(expr_js):
                    return True
            except PlaywrightError:
                pass
            time.sleep(interval)
        return False

    EXPAND_JS = """
() => {
  const re = /^展开\s*\d+\s*条回复$/;
  const nodes = Array.from(document.querySelectorAll('span, div, button, p'));
  for (const el of nodes) {
    const text = (el.innerText || '').trim();
    if (!re.test(text)) continue;
    if (el.getBoundingClientRect().width <= 0) continue;
    el.scrollIntoView({ block: 'center' });
    el.click();
    return true;
  }
  return false;
}
"""

    def expand_one(self, page: Page, timeout: float = 1500) -> bool:
        """点开一条「展开 N 条回复」，让页面自己发楼中楼请求。

        先用 JS 直接触发：元素在视口外或被浮层遮挡时，Playwright 的真实鼠标
        点击会失败；JS click 绕开命中测试，再用真实点击兜底。
        """
        # 必须用真实鼠标事件：JS 的 el.click() 在抖音上不触发 React 的展开逻辑，
        # 只会因为 scrollIntoView 顺带加载出更多主评论，看起来像成功。
        try:
            locator = page.get_by_text(EXPAND_TEXT_RE)
            if locator.count() == 0:
                return False
            first = locator.first
            first.scroll_into_view_if_needed(timeout=1200)
            first.click(timeout=timeout)
            return True
        except PlaywrightError:
            pass

        # 兜底：元素被浮层挡住时再试 JS 触发
        try:
            return bool(page.evaluate(self.EXPAND_JS))
        except PlaywrightError:
            return False

    def wait_growth(self, page: Page, expr_js: str, before: int,
                    timeout: float = 4.0, interval: float = 0.4) -> bool:
        """等页面里的评论条数真的长出来，比固定 sleep 可靠。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.check_stop()
            try:
                if page.evaluate(expr_js) > before:
                    return True
            except PlaywrightError:
                pass
            time.sleep(interval)
        return False

    def page_text(self, page: Page) -> str:
        try:
            return (page.evaluate("() => (document.body && document.body.innerText) || ''") or "")[:600]
        except PlaywrightError:
            return ""

    def scroll(self, page: Page, script: str = SCROLL_JS) -> int:
        try:
            return int(page.evaluate(script) or 0)
        except PlaywrightError:
            return 0

    def scroll_once(self, page: Page) -> int:
        return self.scroll(page, SCROLL_JS)

    def drain(
        self,
        bucket: list[Any],
        seen: set[str],
        parser: Callable[[Any], list[Any]],
        key: Callable[[Any], str],
        on_payload: Callable[[Any], None] | None = None,
    ) -> list[Any]:
        """把拦截到的新响应解析成对象，按平台原生 id 去重。"""
        fresh: list[Any] = []
        while bucket:
            payload = bucket.pop(0)
            if on_payload is not None:
                on_payload(payload)
            for item in parser(payload):
                k = key(item)
                if not k or k in seen:
                    continue
                seen.add(k)
                fresh.append(item)
        return fresh

    def scroll_until(
        self,
        page: Page,
        *,
        counter: Callable[[], int],
        limit: int,
        idle_rounds: int = 3,
        max_rounds: int = 120,
        pause: tuple[float, float] = (0.9, 1.6),
    ) -> None:
        """反复滚动直到计数达标、或连续 idle_rounds 轮无增长。"""
        idle = 0
        for _ in range(max_rounds):
            self.check_stop()
            if counter() >= limit:
                return
            before = counter()
            self.scroll_once(page)
            time.sleep(random.uniform(*pause))
            self.guard(page)
            if counter() > before:
                idle = 0
            else:
                idle += 1
                if idle >= idle_rounds:
                    return
