from __future__ import annotations

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.responses import FileResponse

from . import db
from .config import get_settings
from .jobs import JobManager
from .paths import bundle_dir
from .routers import auth, data, tasks

STATIC_DIR = bundle_dir() / "app" / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    settings = get_settings()
    app.state.settings = settings
    app.state.jobs = JobManager(settings)
    app.state.jobs.start()
    try:
        yield
    finally:
        app.state.jobs.shutdown()
        db.close_db()


def create_app() -> FastAPI:
    app = FastAPI(
        title="抖音 / 小红书 评论采集器",
        version="0.1.0",
        description=(
            "按关键词检索抖音视频与小红书笔记，采集其评论。\n\n"
            "- 采集方式：Playwright 驱动真实登录态浏览器，拦截页面自身发出的接口响应\n"
            "- 同一时间只跑一个任务（浏览器会话与登录态 profile 不能并行）\n"
            "- 命中验证码时任务进入 need_action，需人工在浏览器窗口完成后继续\n"
        ),
        lifespan=lifespan,
    )

    for module in (tasks, data, auth):
        app.include_router(module.router)

    @app.get("/health", summary="健康检查")
    def health() -> dict[str, str]:
        return {"ok": "true"}

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    return app


app = create_app()
