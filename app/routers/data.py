from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import db, exporters

router = APIRouter(prefix="/api", tags=["data"])


@router.get("/comments", summary="评论列表（分页 + 过滤）")
def list_comments(
    task_id: int | None = None,
    platform: str | None = None,
    keyword: str | None = None,
    q: str | None = None,
    page: int = 1,
    size: int = 50,
) -> dict[str, Any]:
    return db.query_comments(
        task_id=task_id,
        platform=platform,
        keyword=keyword,
        q=q,
        page=page,
        size=size,
    )


class DiagnoseRequest(BaseModel):
    platform: Literal["douyin", "xhs"]
    keyword: str = Field(default="", max_length=100)


@router.post("/diagnostics", summary="诊断某平台某关键词卡在哪")
def start_diagnostics(payload: DiagnoseRequest, request: Request) -> dict[str, Any]:
    jobs = request.app.state.jobs
    current = jobs.current()
    if current and current.get("kind") in {"collect", "diagnose"}:
        raise HTTPException(status_code=409, detail="正在采集或诊断，请等当前作业结束")
    keyword = payload.keyword.strip() or "露营"
    jobs.submit_diagnose(payload.platform, keyword)
    return {"ok": True, "message": "诊断已开始，会打开浏览器窗口观察页面"}


@router.get("/diagnostics/latest", summary="最近一次诊断结果")
def latest_diagnostics(request: Request) -> dict[str, Any]:
    return request.app.state.jobs.diagnosis()


@router.get("/comments/grouped", summary="按内容分组的评论树")
def grouped_comments(
    task_id: int,
    q: str | None = None,
    page: int = 1,
    size: int = 5,
) -> dict[str, Any]:
    if db.get_task(task_id) is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return db.grouped_comments(task_id, q=q, page=page, size=size)


@router.get("/export/{task_id}.{fmt}", summary="导出任务评论")
def export(task_id: int, fmt: str) -> FileResponse:
    if fmt not in {"csv", "xlsx"}:
        raise HTTPException(status_code=400, detail="仅支持 csv / xlsx")
    task = db.get_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")

    path: Path = exporters.export_task(task_id, fmt)
    media = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if fmt == "xlsx"
        else "text/csv; charset=utf-8"
    )
    return FileResponse(path, media_type=media, filename=path.name)
