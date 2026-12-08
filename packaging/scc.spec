# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置（onefile）。

playwright 的 driver 是 node 可执行文件，必须整包收进来，否则 exe 里
browser_type.launch 会找不到驱动；浏览器内核不打包，运行时用本机 Chrome
（SCC_BROWSER_CHANNEL=chrome），否则产物会再大 150MB。
"""
import os

from PyInstaller.utils.hooks import collect_all, collect_submodules

# spec 里的相对路径是相对 spec 所在目录解析的，必须显式算出项目根
PROJECT_ROOT = os.path.dirname(os.path.abspath(SPECPATH))

datas, binaries, hiddenimports = collect_all("playwright")
datas += [(os.path.join(PROJECT_ROOT, "app", "static"), "app/static")]

hiddenimports += collect_submodules("uvicorn")
hiddenimports += [
    "app.main",
    "app.cli",
    "app.jobs",
    "app.doctor",
    "app.dom",
    "app.parsers",
    "app.exporters",
    "app.browser",
    "app.paths",
    "app.collectors.douyin",
    "app.collectors.xhs",
    "app.routers.tasks",
    "app.routers.data",
    "app.routers.auth",
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.loops.asyncio",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
]

a = Analysis(
    [os.path.join(PROJECT_ROOT, "launcher.py")],
    pathex=[PROJECT_ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "numpy", "pandas", "matplotlib", "PIL"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="SocialCommentCollector",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
