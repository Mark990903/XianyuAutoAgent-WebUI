from __future__ import annotations

import os
import sys
import time
from typing import Any, Dict, List, Optional

from dotenv import dotenv_values

from web_ui.paths import get_app_dir, get_bundle_dir, get_env_path


def _ensure_repo_importable() -> None:
    for p in (str(get_app_dir()), str(get_bundle_dir())):
        if p not in sys.path:
            sys.path.insert(0, p)


def simulate_chat(
    user_msg: str,
    item_desc: str,
    history: Optional[List[Dict[str, str]]] = None,
    bargain_count: int = 0,
    prompt_overrides: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    """Run XianyuReplyBot in-process for safe sandbox testing without hitting Xianyu."""
    _ensure_repo_importable()

    env_vals = dotenv_values(get_env_path())
    api_key = (env_vals.get("API_KEY") or os.getenv("API_KEY") or "").strip()
    base_url = (
        env_vals.get("MODEL_BASE_URL")
        or os.getenv("MODEL_BASE_URL")
        or "https://dashscope.aliyuncs.com/compatible-mode/v1"
    ).strip()
    model_name = (
        env_vals.get("MODEL_NAME") or os.getenv("MODEL_NAME") or "qwen-max"
    ).strip()

    if not api_key or "默认使用" in api_key:
        raise ValueError("尚未配置有效的 API_KEY，请先在「配置中心」填好大模型 API Key。")

    # Sync env vars so XianyuAgent reads latest values
    os.environ["API_KEY"] = api_key
    os.environ["MODEL_BASE_URL"] = base_url
    os.environ["MODEL_NAME"] = model_name

    prev_cwd = os.getcwd()
    start_ts = time.perf_counter()
    try:
        os.chdir(get_app_dir())
        from XianyuAgent import IntentRouter, XianyuReplyBot  # type: ignore

        bot = XianyuReplyBot()
        if prompt_overrides:
            mapping = {
                "classify": "classify_prompt",
                "price": "price_prompt",
                "tech": "tech_prompt",
                "default": "default_prompt",
            }
            changed = False
            for k, attr in mapping.items():
                val = prompt_overrides.get(k)
                if val is not None and val.strip():
                    setattr(bot, attr, val)
                    changed = True
            if changed:
                bot._init_agents()
                bot.router = IntentRouter(bot.agents["classify"])

        context: List[Dict[str, str]] = []
        if history:
            for item in history:
                role = item.get("role")
                content = item.get("content", "")
                if role in ("user", "assistant") and content:
                    context.append({"role": role, "content": content})

        if bargain_count > 0:
            context.append(
                {"role": "system", "content": f"当前议价次数: {bargain_count}"}
            )

        reply = bot.generate_reply(
            user_msg=user_msg,
            item_desc=item_desc or "闲鱼商品（未填写详细描述）",
            context=context,
        )
        intent = bot.last_intent or "default"
        next_bargain = bargain_count + (1 if intent == "price" else 0)
        elapsed_ms = int((time.perf_counter() - start_ts) * 1000)

        return {
            "intent": intent,
            "reply": reply,
            "no_reply": reply == "-" or intent == "no_reply",
            "bargain_count": next_bargain,
            "elapsed_ms": elapsed_ms,
            "model": model_name,
        }
    finally:
        os.chdir(prev_cwd)
