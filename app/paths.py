"""路径解析：兼容源码运行与 PyInstaller 打包后的 exe。

打包成单文件 exe 后 `__file__` 指向解包出的临时目录，不能再用它定位
.env / profiles / data；这些必须落在 exe 同级的用户目录里。
"""
from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """用户数据根目录：源码模式是项目根，打包后是 exe 所在目录。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def bundle_dir() -> Path:
    """只读资源目录（static 等）。onefile 模式下是临时解包目录。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent.parent
