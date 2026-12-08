from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException, Request

router = APIRouter(prefix="/api/auth", tags=["auth"])

PLATFORMS = {"douyin": "抖音", "xhs": "小红书"}


def _read_state(settings: Any, platform: str) -> dict[str, Any]:
    path = settings.profile_root / platform / ".state.json"
    if not path.exists():
        return {"logged_in": False, "checked_at": "", "message": "尚未登录"}
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {"logged_in": False, "checked_at": "", "message": "登录态文件损坏"}


@router.get("/status", summary="两平台登录态")
def status(request: Request) -> dict[str, Any]:
    settings = request.app.state.settings
    jobs = request.app.state.jobs
    platforms: dict[str, Any] = {}
    for key, label in PLATFORMS.items():
        state = _read_state(settings, key)
        platforms[key] = {
            "platform": key,
            "label": label,
            "logged_in": bool(state.get("logged_in")),
            "checked_at": state.get("checked_at", ""),
            "message": state.get("message", ""),
            "profile": str(settings.profile_root / key),
        }
    return {
        "platforms": platforms,
        "current": jobs.current(),
        "queue_size": jobs.queue_size(),
    }


def _ensure_idle(request: Request) -> None:
    jobs = request.app.state.jobs
    current = jobs.current()
    if current and current.get("kind") == "collect":
        raise HTTPException(
            status_code=409,
            detail="正在采集，浏览器会话不能并行；请等当前任务结束或先停止任务",
        )


@router.post("/{platform}/login", summary="打开登录窗口")
def login(platform: str, request: Request) -> dict[str, Any]:
    if platform not in PLATFORMS:
        raise HTTPException(status_code=404, detail="未知平台")
    _ensure_idle(request)
    request.app.state.jobs.submit_login(platform)
    return {
        "ok": True,
        "message": f"已打开{PLATFORMS[platform]}登录窗口，请在弹出的浏览器里扫码",
    }


@router.post("/{platform}/verify", summary="检测登录态是否仍有效")
def verify(platform: str, request: Request) -> dict[str, Any]:
    if platform not in PLATFORMS:
        raise HTTPException(status_code=404, detail="未知平台")
    _ensure_idle(request)
    request.app.state.jobs.submit_verify(platform)
    return {"ok": True, "message": "正在检测登录态"}
