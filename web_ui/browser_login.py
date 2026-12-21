from __future__ import annotations

import asyncio
import json
import os
import platform
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
import websockets

GOOFISH_URL = "https://www.goofish.com"
LOGIN_TIMEOUT_SEC = 300
POST_AUTH_GRACE_SEC = 4.0
PROFILE_PREFIX = "xianyu_login_"


def _find_chromium_browser() -> Optional[Tuple[str, str]]:
    """Locate an installed Chromium-based browser (Chrome / Edge / Chromium)."""
    system = platform.system()
    candidates: List[Tuple[str, str]] = []

    if system == "Windows":
        roots = [
            os.environ.get("PROGRAMFILES", ""),
            os.environ.get("PROGRAMFILES(X86)", ""),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        rel_paths = [
            ("Google Chrome", r"Google\Chrome\Application\chrome.exe"),
            ("Microsoft Edge", r"Microsoft\Edge\Application\msedge.exe"),
            ("Brave", r"BraveSoftware\Brave-Browser\Application\brave.exe"),
        ]
        for name, rel in rel_paths:
            for root in roots:
                if root:
                    candidates.append((name, os.path.join(root, rel)))
        for name, cmd in [
            ("Google Chrome", "chrome"),
            ("Microsoft Edge", "msedge"),
        ]:
            found = shutil.which(cmd)
            if found:
                candidates.append((name, found))

    elif system == "Darwin":
        candidates = [
            ("Google Chrome", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            ("Microsoft Edge", "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            ("Chromium", "/Applications/Chromium.app/Contents/MacOS/Chromium"),
            ("Brave", "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
        ]

    else:
        # On headless Linux / Docker without a display, browser login is unavailable.
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return None
        for name, cmd in [
            ("Google Chrome", "google-chrome"),
            ("Google Chrome", "google-chrome-stable"),
            ("Microsoft Edge", "microsoft-edge"),
            ("Chromium", "chromium"),
            ("Chromium", "chromium-browser"),
        ]:
            found = shutil.which(cmd)
            if found:
                candidates.append((name, found))

    for name, path in candidates:
        if path and os.path.isfile(path):
            return path, name
    return None


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _cleanup_stale_profiles() -> None:
    """Best-effort cleanup of old temporary login profiles that are no longer in use."""
    tmp_root = Path(tempfile.gettempdir())
    now = time.time()
    try:
        for entry in tmp_root.iterdir():
            if not entry.is_dir() or not entry.name.startswith(PROFILE_PREFIX):
                continue
            try:
                # Only attempt to remove profiles older than 1 hour.
                if now - entry.stat().st_mtime > 3600:
                    shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                pass
    except OSError:
        pass


def _extract_goofish_cookies(raw_cookies: List[Dict[str, Any]]) -> Dict[str, str]:
    """Filter CDP cookies for goofish.com and deduplicate by name."""
    # Sort so more specific / root goofish.com cookies win over less specific ones.
    filtered: List[Dict[str, Any]] = []
    for c in raw_cookies:
        domain = str(c.get("domain", "")).lstrip(".").lower()
        if domain == "goofish.com" or domain.endswith(".goofish.com"):
            filtered.append(c)

    # Prefer exact .goofish.com / goofish.com last so they overwrite subdomain duplicates.
    def _priority(c: Dict[str, Any]) -> Tuple[int, float]:
        domain = str(c.get("domain", "")).lstrip(".").lower()
        is_root = 1 if domain == "goofish.com" else 0
        expires = float(c.get("expires") or 0)
        return (is_root, expires)

    filtered.sort(key=_priority)

    result: Dict[str, str] = {}
    for c in filtered:
        name = str(c.get("name", "")).strip()
        value = str(c.get("value", "")).strip()
        if name:
            result[name] = value
    return result


def _get_cdp_ws_urls(port: int) -> Tuple[Optional[str], Optional[str]]:
    """Return (browser_ws_url, page_ws_url) from local CDP HTTP endpoint."""
    browser_ws: Optional[str] = None
    page_ws: Optional[str] = None

    try:
        resp = requests.get(f"http://127.0.0.1:{port}/json/version", timeout=1.5)
        if resp.ok:
            browser_ws = resp.json().get("webSocketDebuggerUrl")
    except Exception:
        pass

    try:
        resp = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=1.5)
        if resp.ok:
            targets = resp.json()
            if isinstance(targets, list):
                for t in targets:
                    if t.get("type") == "page" and t.get("webSocketDebuggerUrl"):
                        url = str(t.get("url", ""))
                        if "goofish.com" in url:
                            page_ws = t["webSocketDebuggerUrl"]
                            break
                        if not page_ws:
                            page_ws = t["webSocketDebuggerUrl"]
    except Exception:
        pass

    return browser_ws, page_ws


async def _fetch_cookies_via_cdp(ws_url: str, method: str) -> List[Dict[str, Any]]:
    async with websockets.connect(ws_url, max_size=10 * 1024 * 1024, open_timeout=3, close_timeout=2) as ws:
        await ws.send(json.dumps({"id": 1, "method": method}))
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            remaining = max(0.1, deadline - time.monotonic())
            raw = await asyncio.wait_for(ws.recv(), timeout=remaining)
            msg = json.loads(raw)
            if msg.get("id") == 1:
                if "error" in msg:
                    raise RuntimeError(str(msg["error"]))
                return msg.get("result", {}).get("cookies", []) or []
    return []


class BrowserLoginManager:
    """Launch local Edge/Chrome with CDP to capture Xianyu login cookies without closing the browser."""

    def __init__(self) -> None:
        self._state: str = "idle"  # idle | launching | waiting | success | cancelled | timeout | error
        self._message: str = ""
        self._browser_name: Optional[str] = None
        self._cookie: str = ""
        self._unb: str = ""
        self._cookie_count: int = 0
        self._task: Optional[asyncio.Task[Any]] = None
        self._proc: Optional[subprocess.Popen[Any]] = None
        self._port: Optional[int] = None

    def check_available(self) -> Dict[str, Any]:
        found = _find_chromium_browser()
        if not found:
            return {"available": False, "browser_name": None}
        return {"available": True, "browser_name": found[1]}

    def status(self) -> Dict[str, Any]:
        return {
            "state": self._state,
            "message": self._message,
            "browser_name": self._browser_name,
            "cookie": self._cookie if self._state == "success" else "",
            "unb": self._unb if self._state == "success" else "",
            "cookie_count": self._cookie_count if self._state == "success" else 0,
        }

    def cancel(self) -> Dict[str, Any]:
        """Stop waiting for login without closing the opened browser window."""
        if self._task and not self._task.done():
            self._task.cancel()
        self._task = None
        if self._state in ("launching", "waiting"):
            self._state = "cancelled"
            self._message = "已取消等待（打开的浏览器窗口已保留，可自行关闭）"
        return self.status()

    async def start(self) -> Dict[str, Any]:
        found = _find_chromium_browser()
        if not found:
            self._state = "error"
            self._message = "未在本机检测到 Chrome 或 Edge 浏览器，请使用下方手动粘贴方式"
            raise RuntimeError(self._message)

        browser_path, browser_name = found

        # Cancel any previous polling task (do NOT terminate any previously opened browser window).
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

        _cleanup_stale_profiles()

        port = _pick_free_port()
        profile_dir = Path(tempfile.gettempdir()) / f"{PROFILE_PREFIX}{int(time.time())}_{port}"
        profile_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            browser_path,
            f"--remote-debugging-port={port}",
            "--remote-allow-origins=*",
            f"--user-data-dir={profile_dir}",
            "--no-first-run",
            "--no-default-browser-check",
            GOOFISH_URL,
        ]

        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception as e:
            self._state = "error"
            self._message = f"启动 {browser_name} 失败: {e}"
            raise RuntimeError(self._message) from e

        self._proc = proc
        self._port = port
        self._browser_name = browser_name
        self._cookie = ""
        self._unb = ""
        self._cookie_count = 0
        self._state = "launching"
        self._message = f"正在启动 {browser_name}，打开闲鱼网页版..."

        self._task = asyncio.create_task(self._poll_login(proc, port, browser_name))
        return self.status()

    async def _poll_login(self, proc: subprocess.Popen[Any], port: int, browser_name: str) -> None:
        started_at = time.monotonic()
        cdp_ready = False
        auth_first_seen_at: Optional[float] = None
        last_cookies: Dict[str, str] = {}

        try:
            # Phase 1: Wait for CDP HTTP endpoint to become reachable (up to 15s).
            while time.monotonic() - started_at < 15.0:
                if proc.poll() is not None:
                    self._state = "cancelled"
                    self._message = f"{browser_name} 窗口已关闭，未完成登录"
                    return
                browser_ws, page_ws = await asyncio.to_thread(_get_cdp_ws_urls, port)
                if browser_ws or page_ws:
                    cdp_ready = True
                    break
                await asyncio.sleep(0.4)

            if not cdp_ready:
                self._state = "error"
                self._message = f"无法连接到 {browser_name} 调试端口，请重试或改用手动粘贴"
                return

            self._state = "waiting"
            self._message = f"已打开 {browser_name}，请在弹出的闲鱼窗口中扫码登录（登录完成后自动获取，窗口不会自动关闭）"

            # Phase 2: Poll cookies until login completes.
            while time.monotonic() - started_at < LOGIN_TIMEOUT_SEC:
                if proc.poll() is not None:
                    self._state = "cancelled"
                    self._message = f"{browser_name} 窗口已关闭，未完成登录"
                    return

                browser_ws, page_ws = await asyncio.to_thread(_get_cdp_ws_urls, port)
                if not browser_ws and not page_ws:
                    self._state = "cancelled"
                    self._message = f"{browser_name} 窗口已关闭，未完成登录"
                    return

                raw_cookies: List[Dict[str, Any]] = []
                try:
                    if browser_ws:
                        raw_cookies = await _fetch_cookies_via_cdp(browser_ws, "Storage.getCookies")
                    elif page_ws:
                        raw_cookies = await _fetch_cookies_via_cdp(page_ws, "Network.getAllCookies")
                except Exception:
                    if page_ws:
                        try:
                            raw_cookies = await _fetch_cookies_via_cdp(page_ws, "Network.getAllCookies")
                        except Exception:
                            raw_cookies = []

                cookies_map = _extract_goofish_cookies(raw_cookies)
                unb = cookies_map.get("unb", "").strip()
                cookie2 = cookies_map.get("cookie2", "").strip()
                h5_tk = cookies_map.get("_m_h5_tk", "").strip()

                if unb and cookie2:
                    last_cookies = cookies_map
                    if auth_first_seen_at is None:
                        auth_first_seen_at = time.monotonic()
                        self._message = "检测到登录成功，正在等待 Cookie 同步完成..."

                    # Wait briefly for _m_h5_tk to be set by post-login page load, or finish after grace period.
                    if h5_tk or (time.monotonic() - auth_first_seen_at >= POST_AUTH_GRACE_SEC):
                        cookie_str = "; ".join(f"{k}={v}" for k, v in last_cookies.items())
                        self._cookie = cookie_str
                        self._unb = unb
                        self._cookie_count = len(last_cookies)
                        self._state = "success"
                        self._message = (
                            f"已自动获取闲鱼 Cookie（账号 ID: {unb}，共 {len(last_cookies)} 项），"
                            "请点击右上角保存按钮生效。闲鱼窗口已保留，需要关闭时手动关闭即可。"
                        )
                        return

                await asyncio.sleep(1.2)

            self._state = "timeout"
            self._message = "等待扫码登录超时（5 分钟），请重新点击「扫码一键获取」"
        except asyncio.CancelledError:
            raise
        except Exception as e:
            self._state = "error"
            self._message = f"获取 Cookie 时发生异常: {e}"
