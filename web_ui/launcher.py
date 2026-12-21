from __future__ import annotations

import argparse
import os
import runpy
import sys
import threading
import time
import webbrowser

# Ensure project root is on sys.path when launched as `python web_ui/launcher.py`
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from web_ui.paths import ensure_runtime_files, get_app_dir, get_bundle_dir  # noqa: E402


def _ensure_ssl_certs() -> None:
    """Ensure PyInstaller frozen binaries on macOS/Windows find CA certificates."""
    try:
        import certifi

        ca_path = certifi.where()
        if ca_path and os.path.exists(ca_path):
            os.environ.setdefault("SSL_CERT_FILE", ca_path)
            os.environ.setdefault("REQUESTS_CA_BUNDLE", ca_path)
    except Exception:
        pass


def _install_registered_items_only_guard() -> None:
    """Safely skip unregistered items without calling Xianyu's anti-bot detail API."""
    try:
        from loguru import logger
        import XianyuApis  # type: ignore

        def _skip_unregistered_item(self, item_id, retry_count=0):
            logger.warning(
                f"商品 {item_id} 尚未录入「我的商品」，为避免触发闲鱼风控已跳过自动回复（录入后立即生效）"
            )
            return {"error": "unregistered_item_skipped"}

        XianyuApis.XianyuApis.get_item_info = _skip_unregistered_item
    except Exception:
        pass


def _run_worker() -> None:
    """Run upstream main.py directly as a subprocess worker (for frozen .exe mode)."""
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except Exception:
                pass
    _ensure_ssl_certs()
    ensure_runtime_files()
    app_dir = get_app_dir()
    bundle_dir = get_bundle_dir()
    os.chdir(app_dir)
    for p in (str(app_dir), str(bundle_dir)):
        if p not in sys.path:
            sys.path.insert(0, p)
    _install_registered_items_only_guard()
    runpy.run_module("main", run_name="__main__")


def _open_browser_when_ready(host: str, port: int, url: str, timeout: float = 45.0) -> None:
    """Wait until the local HTTP port is actually accepting connections before opening browser."""
    import socket

    def _target() -> None:
        deadline = time.time() + timeout
        probe_host = "127.0.0.1" if host in ("0.0.0.0", "::", "") else host
        while time.time() < deadline:
            try:
                with socket.create_connection((probe_host, port), timeout=0.3):
                    webbrowser.open(url)
                    return
            except OSError:
                time.sleep(0.2)

    threading.Thread(target=_target, daemon=True, name="xianyu-open-browser").start()


def main() -> None:
    # PyInstaller windowed builds can lack the streams Uvicorn checks with isatty().
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")

    _ensure_ssl_certs()
    if "--worker" in sys.argv:
        _run_worker()
        return

    parser = argparse.ArgumentParser(description="XianyuAutoAgent Web UI Launcher")
    parser.add_argument(
        "--host",
        default=os.getenv("WEB_UI_HOST", "127.0.0.1"),
        help="Bind host (default: 127.0.0.1, set 0.0.0.0 for LAN/Docker)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.getenv("WEB_UI_PORT", "8080")),
        help="Bind port (default: 8080)",
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        default=os.getenv("WEB_UI_NO_BROWSER", "").lower() in ("1", "true", "yes"),
        help="Do not open browser automatically",
    )
    parser.add_argument(
        "--no-tray",
        action="store_true",
        default=os.getenv("WEB_UI_NO_TRAY", "").lower() in ("1", "true", "yes"),
        help="Disable system tray / menu bar icon",
    )
    args = parser.parse_args()

    ensure_runtime_files()

    display_host = "127.0.0.1" if args.host in ("0.0.0.0", "::") else args.host
    url = f"http://{display_host}:{args.port}"
    print(f"[XianyuAutoAgent Web UI] 管理界面已启动: {url}", flush=True)

    if not args.no_browser:
        _open_browser_when_ready(args.host, args.port, url)

    import uvicorn
    from web_ui.server import app, register_shutdown_handler, runner

    use_tray = (not args.no_tray) and (sys.platform in ("darwin", "win32"))
    if not use_tray:
        uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
        return

    config = uvicorn.Config(app, host=args.host, port=args.port, log_level="warning")
    server = uvicorn.Server(config)

    from web_ui.tray import TrayController

    def _shutdown_all() -> None:
        try:
            runner.notify_app_shutdown()
            time.sleep(0.5)
        except Exception:
            pass
        try:
            runner.stop()
        except Exception:
            pass
        server.should_exit = True
        threading.Timer(1.2, lambda: os._exit(0)).start()

    tray = TrayController(
        url=url,
        on_restart_bot=lambda: runner.restart(),
        on_quit=_shutdown_all,
    )
    register_shutdown_handler(tray.stop)

    server_thread = threading.Thread(target=server.run, daemon=True, name="xianyu-uvicorn")
    server_thread.start()

    try:
        tray.run_blocking()
    except Exception:
        # Fallback if headless environment cannot initialize tray
        server_thread.join()
    finally:
        _shutdown_all()


if __name__ == "__main__":
    main()
