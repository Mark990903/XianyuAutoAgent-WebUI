from __future__ import annotations

import asyncio
import json
import os
import platform
import re
import shutil
import sqlite3
import sys
import time
from contextlib import asynccontextmanager
from typing import Any, Dict, List, Optional

from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from openai import OpenAI
from pydantic import BaseModel
import requests

from web_ui.bot_runner import BotRunner
from web_ui.browser_login import BrowserLoginManager
from web_ui.paths import (
    PROMPT_META,
    ensure_runtime_files,
    get_bundle_dir,
    get_db_path,
    get_env_path,
    get_prompts_dir,
    get_static_dir,
    is_frozen,
)
from web_ui.sandbox import simulate_chat
from web_ui.updater import AppUpdater
from web_ui.version import APP_VERSION

KNOWN_ENV_KEYS = [
    "API_KEY",
    "COOKIES_STR",
    "MODEL_BASE_URL",
    "MODEL_NAME",
    "TOGGLE_KEYWORDS",
    "SIMULATE_HUMAN_TYPING",
    "LOG_LEVEL",
    "WEB_UI_PASSWORD",
]

PROMPT_BY_KEY = {item["key"]: item for item in PROMPT_META}

runner = BotRunner()
updater = AppUpdater()
browser_login = BrowserLoginManager()
_shutdown_callbacks: List[Any] = []


def register_shutdown_handler(cb: Any) -> None:
    _shutdown_callbacks.append(cb)


def _read_env_dict() -> Dict[str, str]:
    env_path = get_env_path()
    if not env_path.exists():
        return {}
    raw = dotenv_values(env_path)
    return {k: (v or "") for k, v in raw.items() if k}


def _is_env_ready(cfg: Dict[str, str]) -> bool:
    api_key = cfg.get("API_KEY", "").strip()
    cookie = cfg.get("COOKIES_STR", "").strip()
    if not api_key or "默认使用" in api_key:
        return False
    if not cookie or "your_cookies" in cookie:
        return False
    return True


def _write_env_updates(updates: Dict[str, str]) -> None:
    env_path = get_env_path()
    existing_lines: List[str] = []
    if env_path.exists():
        existing_lines = env_path.read_text(encoding="utf-8").splitlines()

    cleaned: Dict[str, str] = {}
    for k, v in updates.items():
        if v is None:
            continue
        val = str(v).replace("\r", "").replace("\n", "").strip()
        cleaned[k] = val

    written_keys = set()
    new_lines: List[str] = []
    for line in existing_lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in line:
            new_lines.append(line)
            continue
        key = line.split("=", 1)[0].strip()
        if key in cleaned:
            new_lines.append(f"{key}={cleaned[key]}")
            written_keys.add(key)
        else:
            new_lines.append(line)

    for k, v in cleaned.items():
        if k not in written_keys:
            new_lines.append(f"{k}={v}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")


def _get_ui_password() -> str:
    env_pwd = os.getenv("WEB_UI_PASSWORD", "").strip()
    if env_pwd:
        return env_pwd
    return _read_env_dict().get("WEB_UI_PASSWORD", "").strip()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_runtime_files()
    runner.bind_loop(asyncio.get_running_loop())

    auto_start = os.getenv("AUTO_START_BOT", "true").lower() in ("1", "true", "yes")
    if auto_start and _is_env_ready(_read_env_dict()):
        runner.start()

    yield
    browser_login.cancel()
    runner.stop()


app = FastAPI(title="XianyuAutoAgent Web UI", lifespan=lifespan)


@app.middleware("http")
async def optional_password_auth(request: Request, call_next):
    pwd = _get_ui_password()
    path = request.url.path
    if pwd and path.startswith("/api/") and path not in ("/api/auth/status", "/api/auth/login"):
        token = request.headers.get("X-UI-Password") or request.cookies.get("xy_ui_pwd") or ""
        if token != pwd:
            return JSONResponse(status_code=401, content={"detail": "需要访问密码"})
    response = await call_next(request)
    if path == "/" or path.startswith("/static/"):
        response.headers.setdefault("Cache-Control", "no-cache, must-revalidate")
    return response


class AuthLoginRequest(BaseModel):
    password: str


class ConfigUpdateRequest(BaseModel):
    API_KEY: Optional[str] = None
    COOKIES_STR: Optional[str] = None
    MODEL_BASE_URL: Optional[str] = None
    MODEL_NAME: Optional[str] = None
    TOGGLE_KEYWORDS: Optional[str] = None
    SIMULATE_HUMAN_TYPING: Optional[str] = None
    LOG_LEVEL: Optional[str] = None
    WEB_UI_PASSWORD: Optional[str] = None
    restart: bool = False


class TestLLMRequest(BaseModel):
    API_KEY: Optional[str] = None
    MODEL_BASE_URL: Optional[str] = None
    MODEL_NAME: Optional[str] = None


class TestCookieRequest(BaseModel):
    COOKIES_STR: Optional[str] = None


class PromptUpdateRequest(BaseModel):
    content: str


class SandboxChatRequest(BaseModel):
    user_msg: str
    item_desc: str = ""
    history: List[Dict[str, str]] = []
    bargain_count: int = 0
    prompt_overrides: Optional[Dict[str, str]] = None


class FetchItemRequest(BaseModel):
    input: str


class SaveItemRequest(BaseModel):
    input: str
    title: str
    price: str = "0"
    description: str = ""


class BatchDeleteItemsRequest(BaseModel):
    item_ids: List[str]


class UpdateApplyRequest(BaseModel):
    use_mirror: bool = True
    force: bool = False


@app.get("/")
def serve_index():
    index_path = get_static_dir() / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="前端页面未找到")
    html = index_path.read_text(encoding="utf-8")
    html = html.replace("/static/style.css", f"/static/style.css?v={APP_VERSION}")
    html = html.replace("/static/app.js", f"/static/app.js?v={APP_VERSION}")
    return HTMLResponse(
        content=html,
        headers={"Cache-Control": "no-store, no-cache, must-revalidate"},
    )


@app.get("/api/auth/status")
def auth_status(request: Request):
    pwd = _get_ui_password()
    if not pwd:
        return {"required": False, "authenticated": True}
    token = request.headers.get("X-UI-Password") or request.cookies.get("xy_ui_pwd") or ""
    return {"required": True, "authenticated": token == pwd}


@app.post("/api/auth/login")
def auth_login(req: AuthLoginRequest):
    pwd = _get_ui_password()
    if pwd and req.password != pwd:
        raise HTTPException(status_code=401, detail="密码错误")
    resp = JSONResponse({"ok": True})
    if pwd:
        resp.set_cookie("xy_ui_pwd", pwd, httponly=True, samesite="lax")
    return resp


@app.get("/api/status")
def get_status():
    cfg = _read_env_dict()
    return {
        "bot": runner.status(),
        "env_ready": _is_env_ready(cfg),
        "model_name": cfg.get("MODEL_NAME", "qwen-max"),
        "simulate_human_typing": cfg.get("SIMULATE_HUMAN_TYPING", "True"),
        "app_version": APP_VERSION,
    }


@app.post("/api/bot/start")
def start_bot():
    if not _is_env_ready(_read_env_dict()):
        raise HTTPException(status_code=400, detail="请先在「配置中心」填好有效的 API_KEY 和 COOKIES_STR")
    return {"bot": runner.start()}


@app.post("/api/bot/stop")
def stop_bot():
    return {"bot": runner.stop()}


@app.post("/api/bot/restart")
def restart_bot():
    if not _is_env_ready(_read_env_dict()):
        raise HTTPException(status_code=400, detail="请先在「配置中心」填好有效的 API_KEY 和 COOKIES_STR")
    return {"bot": runner.restart()}


@app.get("/api/logs")
def get_logs(hide_heartbeat: bool = Query(True), limit: int = Query(300, ge=1, le=2000)):
    return {"logs": runner.recent_logs(hide_heartbeat=hide_heartbeat, limit=limit)}


@app.post("/api/logs/clear")
def clear_logs():
    runner.clear_logs()
    return {"ok": True}


def _redact_secrets(text: str) -> str:
    text = re.sub(r"sk-[A-Za-z0-9._-]{10,}", "sk-***REDACTED***", text)
    text = re.sub(r"(cookie2|sgcookie|_m_h5_tk|unb)=[^;\s'\"]+", r"\1=***", text, flags=re.I)
    return text


@app.get("/api/diagnostics")
def export_diagnostics():
    cfg = _read_env_dict()
    st = runner.status()
    recent = runner.recent_logs(hide_heartbeat=True, limit=40)
    lines = [
        "=== XianyuAutoAgent 诊断报告 ===",
        f"版本: v{APP_VERSION} ({'独立版' if is_frozen() else '源码/Docker'})",
        f"系统: {platform.system()} {platform.release()} ({platform.machine()})",
        f"模型: {cfg.get('MODEL_NAME', '-')} | 接口: {cfg.get('MODEL_BASE_URL', '-')}",
        f"配置就绪: {'是' if _is_env_ready(cfg) else '否'} | 拟人延迟: {cfg.get('SIMULATE_HUMAN_TYPING', 'True')}",
        f"运行状态: {'运行中' if st['running'] else '已停止'} | 闲鱼连接: {st['token_ok']} | 退出码: {st['last_exit_code']}",
    ]
    if st.get("last_error"):
        lines.append(f"最近错误: {_redact_secrets(str(st['last_error']))}")
    lines.append("")
    lines.append("--- 最近关键日志 (已自动脱敏) ---")
    for entry in recent:
        lines.append(_redact_secrets(entry.get("text", "")))
    return {"report": "\n".join(lines)}


@app.websocket("/ws/logs")
async def ws_logs(ws: WebSocket):
    pwd = _get_ui_password()
    if pwd:
        token = ws.cookies.get("xy_ui_pwd") or ws.query_params.get("password") or ""
        if token != pwd:
            await ws.close(code=4401)
            return

    await ws.accept()
    q = runner.subscribe()
    try:
        await ws.send_json({"type": "status", "data": runner.status()})
        while True:
            try:
                event = await asyncio.wait_for(q.get(), timeout=15.0)
                await ws.send_json(event)
            except asyncio.TimeoutError:
                await ws.send_json({"type": "status", "data": runner.status()})
    except WebSocketDisconnect:
        pass
    finally:
        runner.unsubscribe(q)


@app.get("/api/config")
def get_config():
    cfg = _read_env_dict()
    result = {k: cfg.get(k, "") for k in KNOWN_ENV_KEYS}
    if not result["MODEL_BASE_URL"]:
        result["MODEL_BASE_URL"] = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    if not result["MODEL_NAME"]:
        result["MODEL_NAME"] = "qwen-max"
    if not result["TOGGLE_KEYWORDS"]:
        result["TOGGLE_KEYWORDS"] = "。"
    if not result["SIMULATE_HUMAN_TYPING"]:
        result["SIMULATE_HUMAN_TYPING"] = "True"
    if not result["LOG_LEVEL"]:
        result["LOG_LEVEL"] = "DEBUG"
    return {"config": result, "env_ready": _is_env_ready(result)}


@app.put("/api/config")
def update_config(req: ConfigUpdateRequest):
    updates: Dict[str, str] = {}
    for k in KNOWN_ENV_KEYS:
        val = getattr(req, k, None)
        if val is not None:
            updates[k] = val
    _write_env_updates(updates)

    bot_state = runner.status()
    if req.restart:
        if _is_env_ready(_read_env_dict()):
            bot_state = runner.restart()
    return {"ok": True, "bot": bot_state, "env_ready": _is_env_ready(_read_env_dict())}


@app.post("/api/config/test-llm")
async def test_llm(req: TestLLMRequest):
    cfg = _read_env_dict()
    api_key = (req.API_KEY if req.API_KEY is not None else cfg.get("API_KEY", "")).strip()
    base_url = (
        req.MODEL_BASE_URL
        if req.MODEL_BASE_URL is not None
        else cfg.get("MODEL_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1")
    ).strip()
    model_name = (
        req.MODEL_NAME if req.MODEL_NAME is not None else cfg.get("MODEL_NAME", "qwen-max")
    ).strip()

    if not api_key or "默认使用" in api_key:
        return {"ok": False, "error": "请先填写有效的 API_KEY"}

    def _call() -> Dict[str, Any]:
        t0 = time.perf_counter()
        try:
            client = OpenAI(api_key=api_key, base_url=base_url, timeout=12.0)
            resp = client.chat.completions.create(
                model=model_name,
                messages=[{"role": "user", "content": "请仅回复OK"}],
                max_tokens=10,
            )
            content = (resp.choices[0].message.content or "").strip()
            return {
                "ok": True,
                "reply": content,
                "model": model_name,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": str(exc),
                "model": model_name,
                "latency_ms": int((time.perf_counter() - t0) * 1000),
            }

    return await asyncio.to_thread(_call)


def _parse_cookie_str(raw: str) -> Dict[str, str]:
    text = raw.replace("\r", "").replace("\n", "").strip()
    if text.lower().startswith("cookie:"):
        text = text[7:].strip()
    cookies: Dict[str, str] = {}
    for part in text.split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        if k:
            cookies[k] = v.strip()
    return cookies


@app.post("/api/config/test-cookie")
async def test_cookie(req: TestCookieRequest):
    cfg = _read_env_dict()
    raw = req.COOKIES_STR if req.COOKIES_STR is not None else cfg.get("COOKIES_STR", "")
    raw = raw.replace("\r", "").replace("\n", "").strip()

    if not raw or "your_cookies" in raw:
        return {"ok": False, "error": "尚未填写闲鱼 Cookie，请先点击「扫码一键获取 Cookie」或手动粘贴"}

    cookies = _parse_cookie_str(raw)
    missing = [k for k in ("unb", "cookie2") if not cookies.get(k)]
    if missing:
        return {
            "ok": False,
            "error": f"Cookie 缺少关键字段（{', '.join(missing)}），请重新扫码获取或复制完整 Cookie",
        }

    def _call() -> Dict[str, Any]:
        t0 = time.perf_counter()
        session = requests.Session()
        session.headers.update(
            {
                "accept": "application/json",
                "accept-language": "zh-CN,zh;q=0.9",
                "origin": "https://www.goofish.com",
                "referer": "https://www.goofish.com/",
                "user-agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/133.0.0.0 Safari/537.36"
                ),
            }
        )
        for k, v in cookies.items():
            session.cookies.set(k, v, domain=".goofish.com")

        try:
            resp = session.post(
                "https://passport.goofish.com/newlogin/hasLogin.do",
                params={"appName": "xianyu", "fromSite": "77"},
                data={
                    "hid": cookies.get("unb", ""),
                    "ltl": "true",
                    "appName": "xianyu",
                    "appEntrance": "web",
                    "_csrf_token": cookies.get("XSRF-TOKEN", ""),
                    "umidToken": "",
                    "hsiz": cookies.get("cookie2", ""),
                    "bizParams": "taobaoBizLoginFrom=web",
                    "mainPage": "false",
                    "isMobile": "false",
                    "lang": "zh_CN",
                    "returnUrl": "",
                    "fromSite": "77",
                    "isIframe": "true",
                    "documentReferer": "https://www.goofish.com/",
                    "defaultView": "hasLogin",
                    "umidTag": "SERVER",
                    "deviceId": cookies.get("cna", ""),
                },
                timeout=10.0,
            )
            res_json = resp.json()
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if isinstance(res_json, dict) and res_json.get("content", {}).get("success"):
                return {
                    "ok": True,
                    "unb": cookies.get("unb", ""),
                    "latency_ms": latency_ms,
                }
            return {
                "ok": False,
                "unb": cookies.get("unb", ""),
                "error": "Cookie 已过期或登录态失效，请重新点击「扫码一键获取 Cookie」",
                "latency_ms": latency_ms,
            }
        except Exception as exc:
            return {
                "ok": False,
                "error": f"闲鱼接口请求失败：{exc}",
                "latency_ms": int((time.perf_counter() - t0) * 1000),
            }

    return await asyncio.to_thread(_call)


@app.get("/api/cookie-login/available")
def cookie_login_available():
    return browser_login.check_available()


@app.post("/api/cookie-login/start")
async def cookie_login_start():
    try:
        return await browser_login.start()
    except RuntimeError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.get("/api/cookie-login/status")
def cookie_login_status():
    return browser_login.status()


@app.post("/api/cookie-login/cancel")
def cookie_login_cancel():
    return browser_login.cancel()


@app.get("/api/prompts")
def list_prompts():
    prompts_dir = get_prompts_dir()
    bundle_prompts = get_bundle_dir() / "prompts"
    items = []
    for meta in PROMPT_META:
        target = prompts_dir / meta["filename"]
        example = prompts_dir / meta["example"]
        if not example.exists():
            example = bundle_prompts / meta["example"]

        content = ""
        if target.exists():
            content = target.read_text(encoding="utf-8")
        elif example.exists():
            content = example.read_text(encoding="utf-8")

        items.append(
            {
                "key": meta["key"],
                "title": meta["title"],
                "desc": meta["desc"],
                "filename": meta["filename"],
                "content": content,
                "has_example": example.exists(),
            }
        )
    return {"prompts": items}


@app.put("/api/prompts/{key}")
def save_prompt(key: str, req: PromptUpdateRequest):
    meta = PROMPT_BY_KEY.get(key)
    if not meta:
        raise HTTPException(status_code=404, detail="未知的专家类型")
    target = get_prompts_dir() / meta["filename"]
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(req.content, encoding="utf-8")
    return {"ok": True, "key": key, "length": len(req.content)}


@app.post("/api/prompts/{key}/reset")
def reset_prompt(key: str):
    meta = PROMPT_BY_KEY.get(key)
    if not meta:
        raise HTTPException(status_code=404, detail="未知的专家类型")
    prompts_dir = get_prompts_dir()
    example = prompts_dir / meta["example"]
    if not example.exists():
        example = get_bundle_dir() / "prompts" / meta["example"]
    if not example.exists():
        raise HTTPException(status_code=404, detail="未找到默认示例模板")

    target = prompts_dir / meta["filename"]
    shutil.copyfile(example, target)
    return {"ok": True, "key": key, "content": target.read_text(encoding="utf-8")}


@app.post("/api/sandbox/chat")
async def sandbox_chat(req: SandboxChatRequest):
    if not req.user_msg.strip():
        raise HTTPException(status_code=400, detail="请输入模拟买家消息")
    try:
        result = await asyncio.to_thread(
            simulate_chat,
            user_msg=req.user_msg.strip(),
            item_desc=req.item_desc,
            history=req.history,
            bargain_count=req.bargain_count,
            prompt_overrides=req.prompt_overrides,
        )
        return result
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"模拟调用失败: {exc}") from exc


def _query_db(sql: str, params: tuple = ()) -> List[Dict[str, Any]]:
    db_path = get_db_path()
    if not db_path.exists():
        return []
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.execute(sql, params)
        return [dict(r) for r in cur.fetchall()]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


@app.get("/api/items")
def list_items():
    rows = _query_db(
        "SELECT item_id, price, description, data, last_updated FROM items ORDER BY last_updated DESC LIMIT 100"
    )
    items = []
    for r in rows:
        title = ""
        try:
            parsed = json.loads(r.get("data") or "{}")
            title = parsed.get("title") or parsed.get("desc", "")[:40]
        except Exception:
            pass
        items.append(
            {
                "item_id": r["item_id"],
                "title": title or f"商品 {r['item_id']}",
                "price": r["price"],
                "description": r["description"] or "",
                "last_updated": r["last_updated"],
            }
        )
    return {"items": items}


def _extract_item_id(raw: str) -> Optional[str]:
    text = (raw or "").strip()
    if not text:
        return None
    m = re.search(r"(?:[?&]id=|itemId=)(\d{8,})", text)
    if m:
        return m.group(1)
    m = re.search(r"\b(\d{10,})\b", text)
    if m:
        return m.group(1)
    return None


@app.post("/api/items/fetch")
async def fetch_item_info(req: FetchItemRequest):
    item_id = _extract_item_id(req.input)
    if not item_id:
        raise HTTPException(
            status_code=400,
            detail="无法识别商品 ID，请粘贴包含 id=数字 的闲鱼链接或纯数字商品 ID",
        )

    cfg = _read_env_dict()
    cookies_str = cfg.get("COOKIES_STR", "").strip()
    if not cookies_str or "your_cookies" in cookies_str:
        raise HTTPException(status_code=400, detail="请先在「配置中心」填好有效的 COOKIES_STR")

    def _do_fetch() -> Dict[str, Any]:
        from web_ui.paths import get_app_dir

        for p in (str(get_app_dir()), str(get_bundle_dir())):
            if p not in sys.path:
                sys.path.insert(0, p)

        prev_cwd = os.getcwd()
        try:
            os.chdir(get_app_dir())
            from XianyuApis import XianyuApis  # type: ignore
            from context_manager import ChatContextManager  # type: ignore
            from utils.xianyu_utils import trans_cookies  # type: ignore

            api_client = XianyuApis()
            parsed_cookies = trans_cookies(cookies_str)
            for k, v in parsed_cookies.items():
                api_client.session.cookies.set(k, v)

            api_result = api_client.get_item_info(item_id)
            if not isinstance(api_result, dict) or "data" not in api_result or "itemDO" not in api_result["data"]:
                raise RuntimeError(f"拉取商品失败: {api_result}")

            item_do = api_result["data"]["itemDO"]
            cm = ChatContextManager(db_path=str(get_db_path()))
            cm.save_item_info(item_id, item_do)

            price = item_do.get("soldPrice", "")
            desc = item_do.get("desc", "") or ""
            title = item_do.get("title") or desc[:40] or f"商品 {item_id}"
            return {
                "item_id": item_id,
                "title": title,
                "price": price,
                "description": desc,
            }
        finally:
            os.chdir(prev_cwd)

    try:
        item = await asyncio.to_thread(_do_fetch)
        return {"ok": True, "item": item}
    except Exception:
        return {
            "ok": False,
            "item_id": item_id,
            "message": "闲鱼当前限制自动读取该商品，请直接手动填写标题、售价和描述后点击保存即可。",
        }


@app.post("/api/items")
def save_item_manual(req: SaveItemRequest):
    item_id = _extract_item_id(req.input)
    if not item_id:
        raise HTTPException(
            status_code=400,
            detail="无法识别商品 ID，请粘贴包含 id=数字 的闲鱼链接或纯数字商品 ID",
        )
    title = req.title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="请填写商品标题")

    try:
        price_val = float(str(req.price).strip() or "0")
    except ValueError:
        raise HTTPException(status_code=400, detail="售价格式不正确，请输入数字")

    from web_ui.paths import get_app_dir

    for p in (str(get_app_dir()), str(get_bundle_dir())):
        if p not in sys.path:
            sys.path.insert(0, p)

    from context_manager import ChatContextManager  # type: ignore

    desc = req.description.strip()
    item_do = {
        "itemId": item_id,
        "title": title,
        "soldPrice": price_val,
        "desc": desc or title,
        "source": "manual",
    }
    cm = ChatContextManager(db_path=str(get_db_path()))
    cm.save_item_info(item_id, item_do)
    return {
        "ok": True,
        "item": {
            "item_id": item_id,
            "title": title,
            "price": price_val,
            "description": desc,
        },
    }


@app.post("/api/items/batch-delete")
def batch_delete_items(req: BatchDeleteItemsRequest):
    ids = [str(x).strip() for x in req.item_ids if str(x).strip()]
    if not ids:
        return {"ok": True, "deleted": 0}
    db_path = get_db_path()
    if not db_path.exists():
        return {"ok": True, "deleted": 0}
    placeholders = ",".join("?" for _ in ids)
    conn = sqlite3.connect(str(db_path))
    try:
        cur = conn.execute(f"DELETE FROM items WHERE item_id IN ({placeholders})", ids)
        conn.commit()
        deleted = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else len(ids)
    finally:
        conn.close()
    return {"ok": True, "deleted": deleted}


@app.delete("/api/items/{item_id}")
def delete_item(item_id: str):
    db_path = get_db_path()
    if not db_path.exists():
        return {"ok": True}
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("DELETE FROM items WHERE item_id = ?", (item_id,))
        conn.commit()
    finally:
        conn.close()
    return {"ok": True}


@app.get("/api/chats")
def list_chats():
    rows = _query_db(
        """
        SELECT
            m.chat_id,
            m.user_id,
            m.item_id,
            COUNT(*) AS msg_count,
            MAX(m.timestamp) AS last_time,
            (
                SELECT content FROM messages m2
                WHERE m2.chat_id = m.chat_id
                ORDER BY m2.id DESC LIMIT 1
            ) AS last_message,
            COALESCE(b.count, 0) AS bargain_count,
            i.price AS item_price,
            i.description AS item_desc,
            i.data AS item_data
        FROM messages m
        LEFT JOIN chat_bargain_counts b ON b.chat_id = m.chat_id
        LEFT JOIN items i ON i.item_id = m.item_id
        WHERE m.chat_id IS NOT NULL AND m.chat_id != ''
        GROUP BY m.chat_id
        ORDER BY last_time DESC
        LIMIT 100
        """
    )
    for r in rows:
        title = ""
        try:
            parsed = json.loads(r.pop("item_data", None) or "{}")
            title = parsed.get("title") or (parsed.get("desc") or "")[:24]
        except Exception:
            pass
        if not title and r.get("item_desc"):
            title = str(r["item_desc"])[:24]
        r["item_title"] = title or f"商品 {r['item_id']}"
    return {"chats": rows}


@app.get("/api/chats/{chat_id}")
def get_chat_messages(chat_id: str):
    rows = _query_db(
        """
        SELECT id, user_id, item_id, role, content, timestamp
        FROM messages
        WHERE chat_id = ?
        ORDER BY id ASC
        LIMIT 500
        """,
        (chat_id,),
    )
    return {"chat_id": chat_id, "messages": rows}


@app.get("/api/update/check")
async def check_update():
    try:
        return await asyncio.to_thread(updater.check_update)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/update/apply")
async def apply_update(req: UpdateApplyRequest):
    try:
        state = await asyncio.to_thread(
            updater.start_update,
            runner.stop,
            req.use_mirror,
            req.force,
        )
        return {"ok": True, "state": state}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/update/status")
def update_status():
    return {"state": updater.get_state()}


@app.post("/api/app/shutdown")
async def shutdown_app():
    runner.notify_app_shutdown()

    def _exit_later() -> None:
        time.sleep(0.4)
        try:
            runner.stop()
        except Exception:
            pass
        for cb in list(_shutdown_callbacks):
            try:
                cb()
            except Exception:
                pass
        os._exit(0)

    import threading

    threading.Thread(target=_exit_later, daemon=True, name="xianyu-app-shutdown").start()
    return {"ok": True}


static_dir = get_static_dir()
if static_dir.exists():
    app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")
