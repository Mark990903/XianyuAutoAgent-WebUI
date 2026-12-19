from __future__ import annotations

import json
import os
import platform
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Tuple

from web_ui.paths import get_app_dir, is_frozen
from web_ui.version import APP_VERSION, GITHUB_MIRROR_PREFIX, GITHUB_REPO


def _parse_version(v: str) -> Tuple[int, ...]:
    cleaned = v.strip().lstrip("vV")
    parts = re.findall(r"\d+", cleaned)
    return tuple(int(p) for p in parts) if parts else (0,)


def _expected_asset_name() -> Tuple[str, str]:
    """Return (zip_asset_name, inner_executable_name) for current OS."""
    system = platform.system().lower()
    if system == "windows":
        return "XianyuAutoAgent-Windows-x64.zip", "XianyuAutoAgent.exe"
    if system == "darwin":
        return "XianyuAutoAgent-macOS-arm64.zip", "XianyuAutoAgent"
    return "XianyuAutoAgent-Linux-x64.zip", "XianyuAutoAgent"


class AppUpdater:
    """Checks GitHub Releases and performs safe self-update preserving user config."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state: Dict[str, Any] = {
            "stage": "idle",  # idle | checking | downloading | extracting | restarting | done | error
            "progress_pct": 0,
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "message": "",
            "error": None,
            "target_version": None,
        }
        self._last_check: Optional[Dict[str, Any]] = None

    def get_state(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._state)

    def _set_state(self, **kwargs: Any) -> None:
        with self._lock:
            self._state.update(kwargs)

    def check_update(self) -> Dict[str, Any]:
        url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"XianyuAutoAgent-WebUI/{APP_VERSION}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return {
                    "ok": True,
                    "current_version": APP_VERSION,
                    "latest_version": APP_VERSION,
                    "has_update": False,
                    "can_self_update": is_frozen(),
                    "release_notes": "当前仓库暂无正式 Release 版本。",
                    "html_url": f"https://github.com/{GITHUB_REPO}/releases",
                    "asset_name": None,
                    "download_url": None,
                }
            raise RuntimeError(f"检查更新失败 (HTTP {exc.code})") from exc
        except Exception as exc:
            raise RuntimeError(f"无法连接更新服务器检查更新: {exc}") from exc

        latest_tag = str(data.get("tag_name") or "").strip()
        latest_ver = latest_tag.lstrip("vV") or APP_VERSION
        has_update = _parse_version(latest_ver) > _parse_version(APP_VERSION)

        expected_zip, _ = _expected_asset_name()
        matched_asset = None
        for asset in data.get("assets") or []:
            if asset.get("name") == expected_zip:
                matched_asset = asset
                break

        result = {
            "ok": True,
            "current_version": APP_VERSION,
            "latest_version": latest_ver,
            "tag_name": latest_tag,
            "has_update": has_update,
            "can_self_update": is_frozen(),
            "platform": platform.system(),
            "release_notes": data.get("body") or "常规功能优化与问题修复",
            "published_at": data.get("published_at") or "",
            "html_url": data.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases",
            "asset_name": matched_asset.get("name") if matched_asset else expected_zip,
            "asset_size": matched_asset.get("size") if matched_asset else 0,
            "download_url": matched_asset.get("browser_download_url") if matched_asset else None,
        }
        with self._lock:
            self._last_check = result
        return result

    def start_update(
        self,
        stop_bot_cb: Callable[[], Any],
        use_mirror: bool = False,
        force: bool = False,
    ) -> Dict[str, Any]:
        with self._lock:
            if self._state["stage"] in ("downloading", "extracting", "restarting"):
                return dict(self._state)

        info = self.check_update()
        if not info.get("download_url"):
            raise RuntimeError(f"最新版本未找到适配当前系统 ({info.get('asset_name')}) 的安装包")
        if not info.get("has_update") and not force:
            raise RuntimeError("当前已是最新版本，无需更新")
        if not is_frozen():
            raise RuntimeError(
                "当前为源码/Docker 运行模式，不支持二进制自替换；请直接在宿主机运行 git pull 并重启容器。"
            )

        self._set_state(
            stage="downloading",
            progress_pct=0,
            downloaded_bytes=0,
            total_bytes=int(info.get("asset_size") or 0),
            message="正在连接下载服务器...",
            error=None,
            target_version=info["latest_version"],
        )

        threading.Thread(
            target=self._run_update_worker,
            args=(info, stop_bot_cb, use_mirror),
            daemon=True,
            name="xianyu-updater",
        ).start()
        return self.get_state()

    def _download_file(self, url: str, dest: Path, use_mirror: bool) -> None:
        urls = [f"{GITHUB_MIRROR_PREFIX}{url}", url] if use_mirror else [url, f"{GITHUB_MIRROR_PREFIX}{url}"]
        last_err: Optional[Exception] = None

        for idx, candidate in enumerate(urls):
            try:
                label = "加速镜像" if candidate.startswith(GITHUB_MIRROR_PREFIX) else "官方源"
                self._set_state(message=f"正在从 {label} 下载最新版...")
                req = urllib.request.Request(
                    candidate,
                    headers={"User-Agent": f"XianyuAutoAgent-WebUI/{APP_VERSION}"},
                )
                with urllib.request.urlopen(req, timeout=30) as resp:
                    total = int(resp.headers.get("Content-Length") or 0)
                    if total > 0:
                        self._set_state(total_bytes=total)
                    downloaded = 0
                    with open(dest, "wb") as f:
                        while True:
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            f.write(chunk)
                            downloaded += len(chunk)
                            pct = int(downloaded * 100 / total) if total > 0 else 0
                            self._set_state(
                                downloaded_bytes=downloaded,
                                progress_pct=min(99, pct),
                                message=f"正在下载 ({label}) {pct}%",
                            )
                return
            except Exception as exc:
                last_err = exc
                if idx == 0:
                    self._set_state(message="主线路下载失败，自动切换备用线路...")
        raise RuntimeError(f"下载失败: {last_err}")

    def _run_update_worker(
        self,
        info: Dict[str, Any],
        stop_bot_cb: Callable[[], Any],
        use_mirror: bool,
    ) -> None:
        tmp_dir = Path(tempfile.mkdtemp(prefix="xianyu_update_"))
        zip_path = tmp_dir / "release.zip"
        try:
            self._download_file(info["download_url"], zip_path, use_mirror)

            self._set_state(stage="extracting", progress_pct=99, message="下载完成，正在解压校验...")
            _, exe_name = _expected_asset_name()
            app_dir = get_app_dir()
            current_exe = Path(sys.executable).resolve()
            staging_dir = app_dir / "_update_staging"
            if staging_dir.exists():
                import shutil
                shutil.rmtree(staging_dir, ignore_errors=True)
            staging_dir.mkdir(parents=True, exist_ok=True)

            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(staging_dir)

            # Locate extracted executable (supports both root-level and nested single folder)
            staged_exe = staging_dir / exe_name
            staged_root = staging_dir
            if not staged_exe.exists():
                matches = list(staging_dir.rglob(exe_name))
                if not matches:
                    raise RuntimeError(f"压缩包内未找到可执行文件 {exe_name}")
                staged_exe = matches[0]
                staged_root = staged_exe.parent

            if os.name != "nt":
                staged_exe.chmod(staged_exe.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

            self._set_state(
                stage="restarting",
                progress_pct=100,
                message="正在替换主程序并自动重启（配置与聊天记录已保留）...",
            )

            # Stop child bot process gracefully before replacing binary
            try:
                stop_bot_cb()
            except Exception:
                pass

            self._spawn_replace_and_restart(current_exe, staged_root, staging_dir, app_dir)

            # Give HTTP clients a moment to read the 'restarting' state before exiting
            time.sleep(1.2)
            os._exit(0)
        except Exception as exc:
            self._set_state(stage="error", error=str(exc), message=f"更新失败: {exc}")

    def _spawn_replace_and_restart(
        self,
        current_exe: Path,
        staged_root: Path,
        staging_dir: Path,
        app_dir: Path,
    ) -> None:
        args = [a for a in sys.argv[1:] if a != "--worker"]
        if "--no-browser" not in args:
            args.append("--no-browser")

        _, exe_name = _expected_asset_name()
        staged_exe = staged_root / exe_name
        staged_internal = staged_root / "_internal"
        target_internal = app_dir / "_internal"

        # Critical for PyInstaller self-restart: prevent child from reusing old env.
        clean_env = os.environ.copy()
        clean_env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        clean_env.pop("_MEIPASS2", None)

        if os.name == "nt":
            bat_path = app_dir / "_apply_update.bat"
            arg_str = " ".join(f'"{a}"' for a in args)
            internal_cmd = ""
            if staged_internal.exists():
                internal_cmd = (
                    f'if exist "{target_internal}" rmdir /s /q "{target_internal}"\r\n'
                    f'move /y "{staged_internal}" "{target_internal}" >nul\r\n'
                )
            bat_content = (
                "@echo off\r\n"
                "set PYINSTALLER_RESET_ENVIRONMENT=1\r\n"
                "set _MEIPASS2=\r\n"
                "timeout /t 2 /nobreak >nul\r\n"
                f"{internal_cmd}"
                f'move /y "{staged_exe}" "{current_exe}" >nul\r\n'
                f'if exist "{staging_dir}" rmdir /s /q "{staging_dir}"\r\n'
                f'start "" "{current_exe}" {arg_str}\r\n'
                'del "%~f0"\r\n'
            )
            bat_path.write_text(bat_content, encoding="utf-8")
            flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            subprocess.Popen(
                ["cmd.exe", "/c", str(bat_path)],
                cwd=str(app_dir),
                env=clean_env,
                creationflags=flags,
                close_fds=True,
            )
        else:
            sh_path = app_dir / "_apply_update.sh"
            arg_str = " ".join(f'"{a}"' for a in args)
            staged_launcher = staged_root / "启动闲鱼助手.app"
            target_launcher = app_dir / "启动闲鱼助手.app"
            extra_cmds = []
            if staged_internal.exists():
                extra_cmds.append(f'rm -rf "{target_internal}" && mv -f "{staged_internal}" "{target_internal}"')
            if staged_launcher.exists():
                extra_cmds.append(f'rm -rf "{target_launcher}" && mv -f "{staged_launcher}" "{target_launcher}"')
            extra_block = "\n".join(extra_cmds)
            sh_content = (
                "#!/bin/bash\n"
                "export PYINSTALLER_RESET_ENVIRONMENT=1\n"
                "unset _MEIPASS2\n"
                "sleep 2\n"
                f"{extra_block}\n"
                f'rm -f "{current_exe}"\n'
                f'mv -f "{staged_exe}" "{current_exe}"\n'
                f'rm -rf "{staging_dir}"\n'
                f'chmod +x "{current_exe}"\n'
                f'xattr -cr "{app_dir}" 2>/dev/null || true\n'
                f'codesign --force --sign - "{current_exe}" 2>/dev/null || true\n'
                f'nohup "{current_exe}" {arg_str} >"{app_dir}/update_restart.log" 2>&1 &\n'
                'rm -f "$0"\n'
            )
            sh_path.write_text(sh_content, encoding="utf-8")
            sh_path.chmod(0o755)
            subprocess.Popen(
                ["/bin/bash", str(sh_path)],
                cwd=str(app_dir),
                env=clean_env,
                start_new_session=True,
                close_fds=True,
            )
