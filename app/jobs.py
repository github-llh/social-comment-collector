"""单 worker 线程的任务队列。

串行执行是刻意的：浏览器 profile 不能被两个进程/线程同时打开，
而且低频、可见的操作节奏本身就是降低风控概率的手段。
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Any

from . import db
from .browser import BrowserError, BrowserManager
from .collectors import (
    BlockedError,
    CollectorError,
    LoginRequiredError,
    StoppedError,
    make_collector,
)
from .config import Settings
from .models import Platform, dumps

log = logging.getLogger("scc.jobs")

TERMINAL = {"done", "failed", "stopped"}


class JobManager:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._queue: "queue.Queue[tuple[str, dict[str, Any]]]" = queue.Queue()
        self._thread: threading.Thread | None = None
        self._browser: BrowserManager | None = None
        self._shutdown = threading.Event()
        self._lock = threading.RLock()
        self._stop_events: dict[int, threading.Event] = {}
        self._current: dict[str, Any] = {}
        self._diagnosis: dict[str, Any] = {}

    # ------------------------------------------------------------ 生命周期

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._shutdown.clear()
            self._thread = threading.Thread(target=self._loop, name="scc-worker", daemon=True)
            self._thread.start()

    def shutdown(self) -> None:
        self._shutdown.set()
        with self._lock:
            thread = self._thread
        if thread and thread.is_alive():
            thread.join(timeout=15)

    # ------------------------------------------------------------ 提交

    def submit_collect(self, task_id: int) -> None:
        self.start()
        self._stop_events[task_id] = threading.Event()
        self._queue.put(("collect", {"task_id": task_id}))

    def submit_login(self, platform: str) -> None:
        self.start()
        self._queue.put(("login", {"platform": platform}))

    def submit_verify(self, platform: str) -> None:
        self.start()
        self._queue.put(("verify", {"platform": platform}))

    def submit_diagnose(self, platform: str, keyword: str) -> None:
        self.start()
        self._queue.put(("diagnose", {"platform": platform, "keyword": keyword}))

    def diagnosis(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._diagnosis)

    def request_stop(self, task_id: int) -> bool:
        event = self._stop_events.get(task_id)
        if event is None:
            return False
        event.set()
        return True

    def queue_size(self) -> int:
        return self._queue.qsize()

    def current(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._current)

    # ------------------------------------------------------------ 前端状态

    def status(self) -> dict[str, Any]:
        with self._lock:
            current = dict(self._current)
        return {
            "worker_alive": bool(self._thread and self._thread.is_alive()),
            "busy": bool(current),
            "current": current,
            "queue_size": self.queue_size(),
            "tasks": db.pending_task_ids(),
        }

    # ------------------------------------------------------------ worker

    def _loop(self) -> None:
        self._browser = BrowserManager(self.settings)
        try:
            while not self._shutdown.is_set():
                try:
                    kind, payload = self._queue.get(timeout=0.5)
                except queue.Empty:
                    continue
                try:
                    self._dispatch(kind, payload)
                except Exception:
                    log.exception("job %s 执行异常", kind)
                finally:
                    with self._lock:
                        self._current = {}
                    self._queue.task_done()
        finally:
            if self._browser is not None:
                self._browser.shutdown()
            self._browser = None

    def _dispatch(self, kind: str, payload: dict[str, Any]) -> None:
        if kind == "collect":
            self._run_collect(int(payload["task_id"]))
        elif kind == "login":
            self._run_login(str(payload["platform"]))
        elif kind == "verify":
            self._run_verify(str(payload["platform"]))
        elif kind == "diagnose":
            self._run_diagnose(str(payload["platform"]), str(payload["keyword"]))

    # ------------------------------------------------------------ 登录

    def _run_login(self, platform: str) -> None:
        assert self._browser is not None
        label = Platform(platform).label
        self._set_current("login", None, f"{label}：请在弹出的浏览器窗口扫码登录")
        try:
            try:
                state = self._browser.login(platform)
            except BrowserError as exc:
                log.warning("登录窗口启动失败：%s", exc)
                state = {"logged_in": False, "message": str(exc)}
                self._browser.write_state(platform, False, {"message": str(exc)})
            if state.get("logged_in"):
                self._self_check(platform, label)
            self._set_current("", None, f"{label}：{'登录成功' if state.get('logged_in') else '未登录'}")
        finally:
            self._close(platform)

    def _self_check(self, platform: str, label: str) -> None:
        """登录后立刻验一次搜索页：能拿到卡片才算真的可用。"""
        from .doctor import diagnose

        self._set_current("login", None, f"{label}：登录成功，正在自检搜索页…")
        try:
            report = diagnose(platform, "露营", self.settings, seconds=8.0, browser=self._browser)
            with self._lock:
                self._diagnosis = {
                    "platform": platform,
                    "label": label,
                    "keyword": "露营",
                    "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "ok": True,
                    "logged_in": bool(report.get("logged_in")),
                    "verdict": "登录后自检：" + str(report.get("verdict", "")),
                    "selectors": report.get("selectors", {}),
                    "xhr": (report.get("xhr") or [])[:8],
                    "screenshot": report.get("screenshot", ""),
                    "report": report.get("report", ""),
                }
        except Exception as exc:
            log.warning("登录后自检失败：%s", exc)

    def _run_verify(self, platform: str) -> None:
        assert self._browser is not None
        self._set_current("verify", None, "检测登录态…")
        try:
            self._browser.verify_login(platform)
        except BrowserError:
            self._browser.write_state(platform, False, {"message": "浏览器启动失败"})
        finally:
            self._close(platform)

    # ------------------------------------------------------------ 诊断

    def _run_diagnose(self, platform: str, keyword: str) -> None:
        assert self._browser is not None
        from .doctor import diagnose

        label = Platform(platform).label
        self._set_current("diagnose", None, f"正在诊断 {label} ·「{keyword}」")
        result: dict[str, Any] = {
            "platform": platform, "label": label, "keyword": keyword,
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        }
        try:
            try:
                report = diagnose(platform, keyword, self.settings, seconds=10.0, browser=self._browser)
                result.update({
                    "ok": True,
                    "logged_in": bool(report.get("logged_in")),
                    "verdict": report.get("verdict", ""),
                    "selectors": report.get("selectors", {}),
                    "xhr": (report.get("xhr") or [])[:8],
                    "screenshot": report.get("screenshot", ""),
                    "report": report.get("report", ""),
                })
            except Exception as exc:
                log.exception("诊断失败")
                result.update({"ok": False, "verdict": f"诊断失败：{type(exc).__name__}: {exc}"})
            with self._lock:
                self._diagnosis = result
        finally:
            self._set_current("", None, "")
            self._close(platform)

    # ------------------------------------------------------------ 采集

    def _close(self, platform: str) -> None:
        """每次作业结束都释放浏览器：profile 被长期占用会导致下一次启动直接失败。"""
        if self._browser is None:
            return
        try:
            self._browser.close_platform(platform)
        except Exception:
            log.warning("关闭浏览器失败", exc_info=True)

    def _set_current(self, kind: str, task_id: int | None, message: str) -> None:
        with self._lock:
            if not kind:
                self._current = {}
                return
            self._current = {
                "kind": kind,
                "task_id": task_id,
                "message": message,
                "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            }

    def _run_collect(self, task_id: int) -> None:
        task = db.get_task(task_id)
        if task is None:
            return
        if task.status in TERMINAL:
            return

        stop_event = self._stop_events.setdefault(task_id, threading.Event())
        self._set_current("collect", task_id, f"{Platform(task.platform).label} · {task.keyword}")
        db.update_task(task_id, status="running", started_at=db.now(), error="")

        stats: dict[str, Any] = dict(task.stats or {})
        stats.setdefault("log", [])
        stats.setdefault("errors", [])
        done_ids: list[str] = list((task.checkpoint or {}).get("done_content_ids") or [])

        def emit(kind: str, data: dict[str, Any]) -> None:
            entry = {"time": time.strftime("%H:%M:%S"), "kind": kind, **data}
            stats["log"] = (stats["log"] + [entry])[-150:]
            if kind == "search_done":
                stats["contents"] = data.get("contents", 0)
            elif kind == "progress":
                stats["progress"] = data
            elif kind == "content_done":
                stats["comments"] = data.get("total_comments", stats.get("comments", 0))
                done_ids.append(str(data.get("content_id")))
                db.update_task(task_id, checkpoint_json=dumps({"done_content_ids": done_ids}))
            elif kind == "content_error":
                stats["errors"] = (stats["errors"] + [data])[-50:]
            db.update_task(task_id, stats_json=dumps(stats))

        assert self._browser is not None
        collector = make_collector(
            task.platform, self._browser, self.settings, task, emit, stop_event.is_set
        )
        collector.stats = {"contents": 0, "comments": 0, "errors": []}

        try:
            result = collector.run()
        except StoppedError:
            self._finish(task_id, "stopped", stats, "任务已手动停止")
        except (LoginRequiredError, BlockedError) as exc:
            self._finish(task_id, "need_action", stats, str(exc))
        except CollectorError as exc:
            self._finish(task_id, "failed", stats, str(exc))
        except BrowserError as exc:
            self._finish(task_id, "failed", stats, f"浏览器错误：{exc}")
        except Exception as exc:  # 兜底：任何意外都要落到任务状态里
            log.exception("采集任务 %s 失败", task_id)
            self._finish(task_id, "failed", stats, f"{type(exc).__name__}: {exc}")
        else:
            stats["contents"] = result.get("contents", stats.get("contents", 0))
            stats["comments"] = result.get("comments", stats.get("comments", 0))
            if result.get("errors"):
                stats["errors"] = (stats["errors"] + result["errors"])[-50:]
            self._finish(task_id, "done", stats, "")
        finally:
            self._close(task.platform)

    def _finish(self, task_id: int, status: str, stats: dict[str, Any], error: str) -> None:
        stats["finished_at"] = db.now()
        db.update_task(
            task_id,
            status=status,
            finished_at=db.now(),
            error=error,
            stats_json=dumps(stats),
        )
        self._stop_events.pop(task_id, None)
        self._set_current("", None, "")
