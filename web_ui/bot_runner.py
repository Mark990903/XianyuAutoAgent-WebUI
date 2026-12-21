from __future__ import annotations

import asyncio
import atexit
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from typing import Any, Deque, Dict, List, Optional, Set

from web_ui.paths import get_app_dir, is_frozen

LEVEL_RE = re.compile(r"\|\s*(DEBUG|INFO|WARNING|ERROR|CRITICAL)\s*\|")


class BotRunner:
    """Supervises XianyuAutoAgent main.py as a zero-intrusion child process."""

    def __init__(self, max_logs: int = 2000) -> None:
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen[str]] = None
        self._reader_thread: Optional[threading.Thread] = None
        self._logs: Deque[Dict[str, Any]] = deque(maxlen=max_logs)
        self._seq = 0
        self._started_at: Optional[float] = None
        self._last_exit_code: Optional[int] = None
        self._last_heartbeat_at: Optional[float] = None
        self._token_ok: Optional[bool] = None
        self._last_error: Optional[str] = None

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._subscribers: Set[asyncio.Queue[Dict[str, Any]]] = set()

        atexit.register(self.stop)

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue[Dict[str, Any]]:
        q: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=500)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[Dict[str, Any]]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def _broadcast(self, event: Dict[str, Any]) -> None:
        loop = self._loop
        if not loop or loop.is_closed():
            return
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
            def _put(queue: asyncio.Queue[Dict[str, Any]] = q, item: Dict[str, Any] = event) -> None:
                if queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    queue.put_nowait(item)
                except asyncio.QueueFull:
                    pass
            loop.call_soon_threadsafe(_put)

    def _append_log(self, text: str, level: Optional[str] = None) -> None:
        line = text.rstrip("\r\n")
        if not line:
            return

        detected_level = level
        if not detected_level:
            m = LEVEL_RE.search(line)
            detected_level = m.group(1) if m else "INFO"

        is_heartbeat = ("心跳包已发送" in line) or ("收到心跳响应" in line)
        now = time.time()

        with self._lock:
            if "收到心跳响应" in line:
                self._last_heartbeat_at = now
            if "Token获取成功" in line or "Token刷新成功" in line or "连接注册完成" in line:
                self._token_ok = True
            if detected_level in ("ERROR", "CRITICAL"):
                self._last_error = line
                if "Token" in line or "Cookie" in line or "cookie" in line:
                    self._token_ok = False

            self._seq += 1
            entry = {
                "id": self._seq,
                "ts": now,
                "level": detected_level,
                "text": line,
                "is_heartbeat": is_heartbeat,
            }
            self._logs.append(entry)

        self._broadcast({"type": "log", "data": entry})

    def is_running(self) -> bool:
        with self._lock:
            return self._proc is not None and self._proc.poll() is None

    def _build_command(self) -> List[str]:
        if is_frozen():
            return [sys.executable, "--worker"]
        return [sys.executable, "-u", str(get_app_dir() / "web_ui" / "launcher.py"), "--worker"]

    def start(self) -> Dict[str, Any]:
        with self._lock:
            if self.is_running():
                return self.status()

            app_dir = get_app_dir()
            cmd = self._build_command()
            env = os.environ.copy()
            env["PYTHONUNBUFFERED"] = "1"
            env["PYTHONIOENCODING"] = "utf-8"
            env["PYTHONUTF8"] = "1"

            self._token_ok = None
            self._last_error = None
            self._last_exit_code = None
            self._last_heartbeat_at = None
            self._started_at = time.time()

            creationflags = 0
            if os.name == "nt":
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

            self._proc = subprocess.Popen(
                cmd,
                cwd=str(app_dir),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                creationflags=creationflags,
            )

            self._reader_thread = threading.Thread(
                target=self._read_output,
                args=(self._proc,),
                daemon=True,
                name="xianyu-bot-log-reader",
            )
            self._reader_thread.start()

        self._append_log("[WebUI] 机器人进程已启动", level="INFO")
        self._broadcast({"type": "status", "data": self.status()})
        return self.status()

    def _read_output(self, proc: subprocess.Popen[bytes]) -> None:
        try:
            assert proc.stdout is not None
            for raw_line in iter(proc.stdout.readline, b""):
                try:
                    line = raw_line.decode("utf-8")
                except UnicodeDecodeError:
                    line = raw_line.decode("gbk", errors="replace")
                self._append_log(line)
        except Exception as exc:
            self._append_log(f"[WebUI] 日志读取异常: {exc}", level="ERROR")
        finally:
            code = proc.wait()
            with self._lock:
                if self._proc is proc:
                    self._last_exit_code = code
                    self._proc = None
            self._append_log(f"[WebUI] 机器人进程已退出 (exit_code={code})", level="WARNING" if code != 0 else "INFO")
            self._broadcast({"type": "status", "data": self.status()})

    def stop(self) -> Dict[str, Any]:
        proc: Optional[subprocess.Popen[str]] = None
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                proc = self._proc

        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)
            except Exception:
                pass
            with self._lock:
                if self._proc is proc:
                    self._last_exit_code = proc.returncode
                    self._proc = None
            self._append_log("[WebUI] 已停止机器人进程", level="INFO")
            self._broadcast({"type": "status", "data": self.status()})

        return self.status()

    def restart(self) -> Dict[str, Any]:
        self.stop()
        time.sleep(0.3)
        return self.start()

    def clear_logs(self) -> None:
        with self._lock:
            self._logs.clear()

    def notify_app_shutdown(self) -> None:
        self._broadcast({"type": "app_shutdown"})

    def recent_logs(self, hide_heartbeat: bool = True, limit: int = 300) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._logs)
        if hide_heartbeat:
            items = [x for x in items if not x.get("is_heartbeat")]
        return items[-limit:]

    def status(self) -> Dict[str, Any]:
        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
            uptime = int(time.time() - self._started_at) if (running and self._started_at) else 0
            return {
                "running": running,
                "pid": self._proc.pid if running and self._proc else None,
                "uptime_seconds": uptime,
                "started_at": self._started_at if running else None,
                "last_exit_code": self._last_exit_code,
                "last_heartbeat_at": self._last_heartbeat_at,
                "token_ok": self._token_ok,
                "last_error": self._last_error,
            }
