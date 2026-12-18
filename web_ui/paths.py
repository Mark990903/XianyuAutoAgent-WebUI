from __future__ import annotations

import shutil
import sys
from pathlib import Path

PROMPT_META = [
    {
        "key": "classify",
        "filename": "classify_prompt.txt",
        "example": "classify_prompt_example.txt",
        "title": "意图分类专家",
        "desc": "判断买家消息意图并路由到议价、技术、默认客服或无需回复",
    },
    {
        "key": "price",
        "filename": "price_prompt.txt",
        "example": "price_prompt_example.txt",
        "title": "议价专家",
        "desc": "根据议价次数采用阶梯降价策略，守住底价并促成成交",
    },
    {
        "key": "tech",
        "filename": "tech_prompt.txt",
        "example": "tech_prompt_example.txt",
        "title": "技术支持专家",
        "desc": "解答商品参数、使用方式、定制需求等专业咨询",
    },
    {
        "key": "default",
        "filename": "default_prompt.txt",
        "example": "default_prompt_example.txt",
        "title": "默认客服专家",
        "desc": "处理日常问候、发货、成色、售后等通用问题",
    },
]


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def get_app_dir() -> Path:
    """Writable runtime directory (persisted next to .exe or repo root)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_bundle_dir() -> Path:
    """Read-only bundled resources directory (PyInstaller _MEIPASS or repo root)."""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return get_app_dir()


def get_static_dir() -> Path:
    bundled = get_bundle_dir() / "web_ui" / "static"
    if bundled.exists():
        return bundled
    return Path(__file__).resolve().parent / "static"


def get_env_path() -> Path:
    return get_app_dir() / ".env"


def get_prompts_dir() -> Path:
    return get_app_dir() / "prompts"


def get_db_path() -> Path:
    return get_app_dir() / "data" / "chat_history.db"


def ensure_runtime_files() -> None:
    """Ensure writable .env, data/, and prompts/*_prompt.txt exist."""
    app_dir = get_app_dir()
    bundle_dir = get_bundle_dir()

    (app_dir / "data").mkdir(parents=True, exist_ok=True)
    prompts_dir = get_prompts_dir()
    prompts_dir.mkdir(parents=True, exist_ok=True)

    env_path = get_env_path()
    if not env_path.exists():
        example_env = bundle_dir / ".env.example"
        if example_env.exists():
            shutil.copyfile(example_env, env_path)
        else:
            env_path.write_text(
                "API_KEY=\n"
                "COOKIES_STR=\n"
                "MODEL_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1\n"
                "MODEL_NAME=qwen-max\n"
                "TOGGLE_KEYWORDS=。\n"
                "SIMULATE_HUMAN_TYPING=True\n",
                encoding="utf-8",
            )

    bundle_prompts = bundle_dir / "prompts"
    for item in PROMPT_META:
        example_src = bundle_prompts / item["example"]
        example_dst = prompts_dir / item["example"]
        if example_src.exists() and not example_dst.exists():
            shutil.copyfile(example_src, example_dst)

        target_dst = prompts_dir / item["filename"]
        if not target_dst.exists():
            if example_dst.exists():
                shutil.copyfile(example_dst, target_dst)
            elif example_src.exists():
                shutil.copyfile(example_src, target_dst)
