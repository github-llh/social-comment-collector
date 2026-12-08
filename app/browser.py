"""Playwright 持久化上下文管理：登录窗口、登录态探测、风控探测。

约束：所有方法只能在同一个线程（jobs 的 worker 线程）内调用，
因为 sync Playwright 与 greenlet 绑定，跨线程调用会直接报错。
"""
from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Error as PlaywrightError, Page, sync_playwright

from .config import Settings
from .dom import SEARCH_STATE_JS
from .models import Platform

log = logging.getLogger("scc.browser")

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

HOME_URL = {
    Platform.DOUYIN.value: "https://www.douyin.com/",
    Platform.XHS.value: "https://www.xiaohongshu.com/explore",
}

COOKIE_DOMAIN = {
    Platform.DOUYIN.value: "douyin.com",
    Platform.XHS.value: "xiaohongshu.com",
}

# 真正代表「已登录」的 cookie（ttwid 只是访客标识，不算）
SESSION_COOKIES = {
    Platform.DOUYIN.value: ("sessionid", "sessionid_ss"),
    Platform.XHS.value: ("web_session",),
}

# 风控 / 验证页特征
BLOCK_SELECTORS = [
    "#captcha_container",
    ".captcha-verify-container",
    "#captcha",
    ".verify-bar",
    "#verify-bar",
    ".red-captcha",
    ".captcha-container",
]


def _read_singleton_pid(profile: Path) -> int | None:
    """Chrome 的 SingletonLock 指向 "hostname-pid"；没有锁说明 profile 空闲。"""
    try:
        target = os.readlink(profile / "SingletonLock")
    except OSError:
        return None
    tail = str(target).rsplit("-", 1)[-1]
    return int(tail) if tail.isdigit() else None


def _process_cmdline(pid: int) -> str:
    try:
        if sys.platform == "win32":
            out = subprocess.run(
                ["wmic", "process", "where", f"processid={pid}", "get", "commandline", "/value"],
                capture_output=True, text=True, timeout=5,
            )
        else:
            out = subprocess.run(
                ["ps", "-p", str(pid), "-o", "command="],
                capture_output=True, text=True, timeout=5,
            )
    except (OSError, subprocess.SubprocessError):
        return ""
    return (out.stdout or "").strip()


def _terminate(pid: int) -> None:
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(pid), "/F", "/T"],
                           capture_output=True, timeout=10)
        else:
            os.kill(pid, signal.SIGTERM)
    except (OSError, subprocess.SubprocessError):
        pass


class BrowserError(RuntimeError):
    """浏览器无法启动或处于异常状态。"""


class BrowserManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._owner_thread: int | None = None
        self._pw = None
        self._contexts: dict[str, BrowserContext] = {}
        self._headless: dict[str, bool] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------ 生命周期

    def _assert_thread(self) -> None:
        me = threading.get_ident()
        if self._owner_thread is None:
            self._owner_thread = me
        elif self._owner_thread != me:
            raise BrowserError("浏览器会话只能在采集线程内使用")

    def _ensure_playwright(self):
        self._assert_thread()
        if self._pw is None:
            self._pw = sync_playwright().start()
        return self._pw

    def _ensure_profile_free(self, profile: Path) -> None:
        """清理占着 profile 的残留浏览器。

        Chrome 发现同一个 user-data-dir 已有实例时，会把请求转过去然后自己退出，
        Playwright 拿不到 CDP 连接就报 "正在现有的浏览器会话中打开"。
        上一次任务异常退出留下的进程正是这种情况，不清理掉后续每次都会失败。
        """
        pid = _read_singleton_pid(profile)
        if pid is not None:
            cmdline = _process_cmdline(pid)
            if str(profile) in cmdline:
                log.warning("清理残留浏览器进程 pid=%s（占用 %s）", pid, profile)
                _terminate(pid)
                for _ in range(25):
                    if str(profile) not in _process_cmdline(pid):
                        break
                    time.sleep(0.2)

        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            try:
                (profile / name).unlink()
            except OSError:
                pass

    def _launch(self, kwargs: dict[str, Any], channel: str):
        """带上 channel 回退的一次启动尝试。"""
        try:
            return self._pw.chromium.launch_persistent_context(**kwargs)
        except PlaywrightError as exc:
            message = str(exc).lower()
            if channel and ("executable" in message or "chromium" in message):
                kwargs.pop("channel", None)
                try:
                    return self._pw.chromium.launch_persistent_context(**kwargs)
                except PlaywrightError as inner:
                    raise BrowserError(
                        f"浏览器启动失败：{inner}. 若未安装内核，请执行 "
                        f"`./.venv/bin/python -m playwright install chromium`"
                    ) from inner
            raise

    def headless_for(self, platform: str) -> bool:
        """抖音无界面模式会直接命中「验证码中间页」，因此强制有界面。"""
        if platform == Platform.DOUYIN.value:
            return False
        return self.settings.headless

    def context(self, platform: str, *, headless: bool | None = None) -> BrowserContext:
        """取（或创建）某平台的持久化上下文；headless 变化时重建。"""
        self._assert_thread()
        want_headless = self.headless_for(platform) if headless is None else headless
        with self._lock:
            existing = self._contexts.get(platform)
            if existing is not None:
                if self._headless.get(platform) == want_headless:
                    return existing
                self.close_platform(platform)

            self._ensure_playwright()
            profile = self.settings.profile_root / platform
            profile.mkdir(parents=True, exist_ok=True)
            self._ensure_profile_free(profile)

            kwargs: dict[str, Any] = {
                "user_data_dir": str(profile),
                "headless": want_headless,
                "locale": "zh-CN",
                "timezone_id": "Asia/Shanghai",
                "viewport": {"width": 1440, "height": 900},
                "user_agent": USER_AGENT,
                # Playwright 默认会塞 --no-sandbox，Chrome 会因此弹出
                # 「您使用的是不受支持的命令行标记」黄条；这里连同自动化标记一起去掉。
                "ignore_default_args": ["--enable-automation", "--no-sandbox"],
                "args": [
                    "--disable-blink-features=AutomationControlled",
                    "--no-first-run",
                    "--no-default-browser-check",
                    "--disable-features=Translate",
                ],
            }
            channel = (self.settings.browser_channel or "").strip()
            if channel:
                kwargs["channel"] = channel

            try:
                ctx = self._launch(kwargs, channel)
            except PlaywrightError as exc:
                message = str(exc)
                # 极少数环境（例如以 root 运行）去掉 --no-sandbox 会起不来，退回默认行为
                if "sandbox" in message.lower():
                    kwargs["ignore_default_args"] = ["--enable-automation"]
                    ctx = self._launch(kwargs, "")
                else:
                    raise BrowserError(f"浏览器启动失败：{message}") from exc

            ctx.set_default_timeout(self.settings.page_timeout * 1000)
            ctx.set_default_navigation_timeout(self.settings.nav_timeout * 1000)
            self._contexts[platform] = ctx
            self._headless[platform] = want_headless
            return ctx

    def page(self, platform: str, *, headless: bool | None = None) -> Page:
        ctx = self.context(platform, headless=headless)
        pages = [p for p in ctx.pages if not p.is_closed()]
        page = pages[0] if pages else ctx.new_page()
        page.set_default_timeout(self.settings.page_timeout * 1000)
        return page

    def close_platform(self, platform: str) -> None:
        with self._lock:
            ctx = self._contexts.pop(platform, None)
            self._headless.pop(platform, None)
            if ctx is not None:
                try:
                    ctx.close()
                except PlaywrightError:
                    pass

    def shutdown(self) -> None:
        with self._lock:
            for platform in list(self._contexts):
                self.close_platform(platform)
            if self._pw is not None:
                try:
                    self._pw.stop()
                except PlaywrightError:
                    pass
                self._pw = None

    # ------------------------------------------------------------ 登录态

    def session_cookies(self, platform: str) -> list[dict[str, Any]]:
        ctx = self.context(platform)
        domain = COOKIE_DOMAIN[platform]
        return [c for c in ctx.cookies() if domain in str(c.get("domain", ""))]

    def is_logged_in(self, platform: str) -> bool:
        names = {c.get("name") for c in self.session_cookies(platform) if c.get("value")}
        return any(n in names for n in SESSION_COOKIES[platform])

    def state_file(self, platform: str) -> Path:
        return self.settings.profile_root / platform / ".state.json"

    def read_state(self, platform: str) -> dict[str, Any]:
        path = self.state_file(platform)
        if not path.exists():
            return {"platform": platform, "logged_in": False, "checked_at": "", "cookies": []}
        try:
            return json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return {"platform": platform, "logged_in": False, "checked_at": "", "cookies": []}

    def write_state(self, platform: str, logged_in: bool, extra: dict[str, Any] | None = None) -> dict[str, Any]:
        state = {
            "platform": platform,
            "logged_in": bool(logged_in),
            "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "cookies": [
                {"name": c.get("name"), "domain": c.get("domain"), "expires": c.get("expires")}
                for c in self.session_cookies(platform)
            ],
        }
        if extra:
            state.update(extra)
        path = self.state_file(platform)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")
        return state

    def verify_login(self, platform: str) -> dict[str, Any]:
        logged_in = self.is_logged_in(platform)
        return self.write_state(platform, logged_in)

    def login(self, platform: str, timeout: int | None = None) -> dict[str, Any]:
        """打开有界面的浏览器，等用户扫码；成功后落盘登录态。"""
        timeout = timeout or self.settings.login_timeout
        self.close_platform(platform)
        self.context(platform, headless=False)  # 确保以有界面模式重建上下文
        page = self.page(platform, headless=False)
        page.goto(HOME_URL[platform], wait_until="domcontentloaded")
        deadline = time.time() + timeout
        while time.time() < deadline:
            if self.is_logged_in(platform):
                state = self.write_state(platform, True, {"message": "登录成功"})
                return state
            time.sleep(2.0)
        state = self.write_state(platform, False, {"message": f"等待 {timeout} 秒未检测到登录态"})
        return state

    # ------------------------------------------------------------ 风控

    def detect_block(self, page: Page) -> str:
        """返回状态：空串正常 / captcha / login_required。"""
        try:
            url = (page.url or "").lower()
            if "verify" in url or "captcha" in url:
                return "captcha"
            title = (page.title() or "").strip()
            if "验证码中间页" in title or "安全验证" in title or title == "验证码":
                return "captcha"

            state = page.evaluate(SEARCH_STATE_JS)
            if isinstance(state, dict):
                if state.get("captcha"):
                    return "captcha:page-text"
                if state.get("loginWall"):
                    return "login_required"

            found = page.evaluate(
                """(selectors) => {
                    for (const sel of selectors) {
                        const el = document.querySelector(sel);
                        if (el && el.getBoundingClientRect().width > 0) return sel;
                    }
                    return '';
                }""",
                BLOCK_SELECTORS,
            )
            if found:
                return f"captcha:{found}"
        except PlaywrightError:
            return ""
        return ""

    def wait_block_cleared(self, page: Page, timeout: int = 300) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if not self.detect_block(page):
                return True
            time.sleep(2.0)
        return False
