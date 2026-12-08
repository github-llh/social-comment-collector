from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db
from ..models import Platform

router = APIRouter(prefix="/api/tasks", tags=["tasks"])

STATUS_LABEL = {
    "queued": "排队中",
    "running": "采集中",
    "need_action": "需人工处理",
    "done": "已完成",
    "failed": "失败",
    "stopped": "已停止",
}

RESUMABLE = {"need_action", "failed", "stopped"}


class TaskCreate(BaseModel):
    platform: Literal["douyin", "xhs"]
    keyword: str = Field(min_length=1, max_length=100)
    max_contents: int = Field(default=20, ge=1, le=200)
    max_comments: int = Field(default=100, ge=1, le=2000)
    sort: Literal["general", "latest", "hot"] = "general"
    time_range: Literal["all", "day", "week", "half_year"] = "all"


SLIM_STATS = {"contents", "comments", "progress", "finished_at"}


def task_payload(
    task: db.CollectTask, *, with_contents: bool = False, with_log: bool = True
) -> dict[str, Any]:
    counts = db.task_counts(task.id)
    stats = task.stats if isinstance(task.stats, dict) else {}
    if not with_log:
        stats = {k: v for k, v in stats.items() if k in SLIM_STATS}
    data: dict[str, Any] = {
        "id": task.id,
        "platform": task.platform,
        "platform_label": Platform(task.platform).label,
        "keyword": task.keyword,
        "params": task.params,
        "status": task.status,
        "status_label": STATUS_LABEL.get(task.status, task.status),
        "error": task.error,
        "created_at": task.created_at,
        "started_at": task.started_at,
        "finished_at": task.finished_at,
        "stats": stats,
        "counts": counts,
        "checkpoint": task.checkpoint,
    }
    if with_contents:
        data["contents"] = db.list_contents(task.id)
    return data


@router.post("", summary="新建采集任务")
def create_task(payload: TaskCreate, request: Request) -> dict[str, Any]:
    keyword = payload.keyword.strip()
    if not keyword:
        raise HTTPException(status_code=400, detail="关键词不能为空")

    params = payload.model_dump(exclude={"platform", "keyword"})
    task_id = db.create_task(payload.platform, keyword, params)
    request.app.state.jobs.submit_collect(task_id)
    task = db.get_task(task_id)
    return task_payload(task)


@router.get("", summary="任务列表")
def list_tasks(limit: int = 50, offset: int = 0) -> dict[str, Any]:
    tasks = db.list_tasks(limit=max(1, min(limit, 200)), offset=max(0, offset))
    return {"items": [task_payload(t, with_log=False) for t in tasks]}


@router.get("/{task_id}", summary="任务详情")
def get_task(task_id: int) -> dict[str, Any]:
    task = db.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task_payload(task, with_contents=True)


@router.post("/{task_id}/stop", summary="停止任务")
def stop_task(task_id: int, request: Request) -> dict[str, Any]:
    task = db.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status in {"done", "failed", "stopped"}:
        return task_payload(task)

    signalled = request.app.state.jobs.request_stop(task_id)
    if not signalled and task.status == "queued":
        db.update_task(task_id, status="stopped", finished_at=db.now(), error="任务在排队阶段被取消")
    return task_payload(db.get_task(task_id))


@router.post("/{task_id}/resume", summary="继续任务（含人工处理完验证码后）")
def resume_task(task_id: int, request: Request) -> dict[str, Any]:
    task = db.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task.status not in RESUMABLE:
        raise HTTPException(status_code=409, detail=f"当前状态 {task.status} 不可继续")

    db.update_task(task_id, status="queued", error="", finished_at="")
    request.app.state.jobs.submit_collect(task_id)
    return task_payload(db.get_task(task_id))
