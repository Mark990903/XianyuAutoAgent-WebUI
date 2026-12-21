# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for building XianyuAutoAgent Windows .exe (with Web UI)."""

import os
from PyInstaller.utils.hooks import collect_data_files, collect_submodules

ROOT = os.path.abspath(os.path.join(SPECPATH, "..", ".."))

hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("fastapi")
    + collect_submodules("starlette")
    + collect_submodules("websockets")
    + collect_submodules("pystray")
    + [
        "main",
        "XianyuAgent",
        "XianyuApis",
        "context_manager",
        "utils.xianyu_utils",
        "web_ui.server",
        "web_ui.bot_runner",
        "web_ui.browser_login",
        "web_ui.sandbox",
        "web_ui.paths",
        "web_ui.updater",
        "web_ui.version",
        "web_ui.tray",
        "PIL",
        "PIL.Image",
        "PIL.ImageDraw",
        "openai",
        "loguru",
        "dotenv",
        "requests",
        "sqlite3",
    ]
)

datas = [
    (os.path.join(ROOT, "web_ui", "static"), os.path.join("web_ui", "static")),
    (os.path.join(ROOT, "prompts"), "prompts"),
    (os.path.join(ROOT, ".env.example"), "."),
] + collect_data_files("certifi")

a = Analysis(
    [os.path.join(ROOT, "web_ui", "launcher.py")],
    pathex=[ROOT],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "numpy", "pandas"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="XianyuAutoAgent",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="XianyuAutoAgent",
)
