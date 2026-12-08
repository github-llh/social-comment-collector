"""打包入口：启动本地控制台并自动打开浏览器。

源码运行：  python launcher.py
打包运行：  SocialCommentCollector.exe
"""
from __future__ import annotations

import sys
import threading
import time
import webbrowser

from app.config import get_settings
from app.main import app as fastapi_app


def _open_browser(url: str, delay: float = 2.0) -> None:
    def run() -> None:
        time.sleep(delay)
        try:
            webbrowser.open(url)
        except Exception:
            pass

    threading.Thread(target=run, daemon=True).start()


def main() -> int:
    settings = get_settings()
    url = f"http://{settings.host}:{settings.port}"

    print("=" * 60)
    print("  抖音 / 小红书 评论采集器")
    print(f"  控制台: {url}")
    print("  首次使用请点右上角「登录」扫码；关闭本窗口即退出")
    print("=" * 60)

    import uvicorn

    _open_browser(url)
    try:
        uvicorn.run(fastapi_app, host=settings.host, port=settings.port, log_level="info")
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
