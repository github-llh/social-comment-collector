"""诊断：把「为什么采不到」变成可读的事实，而不是猜。

    python -m app.cli doctor --platform douyin --keyword 露营

会打开有界面的浏览器、访问搜索页、等页面稳定，然后报告：
登录态、页面状态（登录墙/验证码/空白）、关键选择器命中数、最近的 API 请求、
页面文本片段，并把截图存到 data/diagnostics/。
"""
from __future__ import annotations

import json
import time
from typing import Any
from urllib.parse import quote, urlencode

from .browser import BrowserManager
from .config import get_settings, Settings
from .dom import SEARCH_STATE_JS
from .models import Platform

# 只看平台业务接口，静态资源（*.js/css）与埋点噪音太多
API_HINTS = ("/aweme/v1/", "/api/sns/", "/api/sns/web/")

SELECTORS = {
    "douyin": {
        "结果容器": '[data-e2e="scroll-list"]',
        "结果卡片": '[data-e2e="scroll-list"] li a[href*="/video/"]',
        "评论容器": '[data-e2e="comment-list"]',
        "评论条目": '[data-e2e="comment-item"]',
    },
    "xhs": {
        "笔记卡片": "section.note-item",
        "带 token 的卡片": 'section.note-item a[href*="xsec_token="]',
        "评论条目": ".comment-item",
        "登录弹窗": ".login-modal, .reds-mask",
    },
}

COUNT_JS = """
(selectors) => {
  const out = {};
  for (const [name, sel] of Object.entries(selectors)) {
    try { out[name] = document.querySelectorAll(sel).length; } catch (e) { out[name] = -1; }
  }
  return out;
}
"""


def search_url(platform: str, keyword: str) -> str:
    if platform == Platform.DOUYIN.value:
        params = {"type": "video", "sort_type": "0", "publish_time": "0"}
        return f"https://www.douyin.com/search/{quote(keyword, safe='')}?{urlencode(params)}"
    params = {"keyword": keyword, "source": "web_search_result_notes", "type": "51"}
    return f"https://www.xiaohongshu.com/search_result?{urlencode(params, quote_via=quote)}"


def _cookie_names(browser: BrowserManager, platform: str) -> list[str]:
    try:
        return [c.get("name", "") for c in browser.session_cookies(platform) if c.get("value")]
    except Exception:
        return []


def diagnose(
    platform: str,
    keyword: str,
    settings: Settings | None = None,
    seconds: float = 12.0,
    browser: BrowserManager | None = None,
) -> dict[str, Any]:
    settings = settings or get_settings()
    label = Platform(platform).label
    out_dir = settings.data_root / "diagnostics"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    shot = out_dir / f"{platform}-{stamp}.png"
    report_path = out_dir / f"{platform}-{stamp}.json"

    requests: list[str] = []
    report: dict[str, Any] = {
        "platform": platform,
        "label": label,
        "keyword": keyword,
        "url": search_url(platform, keyword),
        "profile": str(settings.profile_root / platform),
        "screenshot": str(shot),
    }

    owns_browser = browser is None
    browser = browser or BrowserManager(settings)
    try:
        page = browser.page(platform)
        page.on("request", lambda r: requests.append(r.url) if any(h in r.url for h in API_HINTS) else None)

        cookies = _cookie_names(browser, platform)
        logged_in = browser.is_logged_in(platform)
        report["cookies"] = cookies
        report["logged_in"] = logged_in

        page.goto(report["url"], wait_until="domcontentloaded")
        time.sleep(seconds)

        report["title"] = (page.title() or "").strip()
        report["final_url"] = page.url
        report["selectors"] = page.evaluate(COUNT_JS, SELECTORS[platform])
        state = page.evaluate(SEARCH_STATE_JS)
        report["page_state"] = state if isinstance(state, dict) else {}
        report["xhr"] = sorted({u.split("?")[0] for u in requests})[:30]
        report["body_text"] = (state.get("text") if isinstance(state, dict) else "") or ""

        try:
            page.screenshot(path=str(shot))
        except Exception:
            report["screenshot"] = ""

        report["verdict"] = _verdict(report)
    finally:
        if owns_browser:
            browser.shutdown()

    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), "utf-8")
    report["report"] = str(report_path)
    return report


def _verdict(report: dict[str, Any]) -> str:
    if not report.get("logged_in"):
        return "未登录：先在控制台点「登录」扫码，然后重跑本诊断"
    state = report.get("page_state") or {}
    if state.get("captcha"):
        return "命中验证码/安全校验：在弹出的浏览器窗口手动完成验证"
    if state.get("loginWall"):
        return "页面要求登录：cookie 存在但服务端不认，重新扫码登录"
    cards = report.get("selectors") or {}
    if any(v for v in cards.values() if isinstance(v, int) and v > 0):
        return "页面已渲染内容：选择器可用，采集逻辑应当能拿到数据"
    if state.get("empty"):
        return "平台返回「无结果」：换个关键词试试"
    return "页面既没有卡片也没有明确的登录墙：看截图与 XHR 列表判断是改版还是被限流"


def format_report(report: dict[str, Any]) -> str:
    lines = [
        f"平台      {report['label']} ({report['platform']})",
        f"关键词    {report['keyword']}",
        f"URL       {report['url']}",
        f"实际地址  {report.get('final_url', '')}",
        f"标题      {report.get('title', '')}",
        f"登录态    {'已登录' if report.get('logged_in') else '未登录'}  cookies={','.join(report.get('cookies') or []) or '（空）'}",
        f"页面状态  登录墙={bool((report.get('page_state') or {}).get('loginWall'))} "
        f"验证码={bool((report.get('page_state') or {}).get('captcha'))} "
        f"空结果={bool((report.get('page_state') or {}).get('empty'))}",
        "选择器    " + "  ".join(f"{k}={v}" for k, v in (report.get("selectors") or {}).items()),
        f"截图      {report.get('screenshot') or '（失败）'}",
        f"报告      {report.get('report', '')}",
        "",
        "结论      " + report.get("verdict", ""),
    ]
    xhr = report.get("xhr") or []
    if xhr:
        lines.append("")
        lines.append("最近的接口请求：")
        lines.extend(f"  - {u}" for u in xhr[:20])
    body = (report.get("body_text") or "").strip()
    if body:
        lines.append("")
        lines.append("页面文本片段：")
        lines.append("  " + body.replace("\n", " | ")[:400])
    return "\n".join(lines)


__all__ = ["diagnose", "format_report", "search_url"]
