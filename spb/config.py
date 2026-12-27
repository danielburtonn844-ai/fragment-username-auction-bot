# -*- coding: utf-8 -*-
"""全局配置：路径、token、默认设置。"""
from __future__ import annotations

import os
import re
from typing import cast
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
DATA_DIR = BASE / "data"
ASSETS = BASE / "assets"
LOGS = BASE / "logs"
BACKUPS = BASE / "backups"
DB_PATH = DATA_DIR / "bot.db"

FONT_BOLD = "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"
FONT_REG = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"


def _read_env(path: Path) -> dict:
    vals: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return vals


_ENV = _read_env(BASE / ".env")
BOT_TOKEN = (os.environ.get("BOT_TOKEN") or _ENV.get("BOT_TOKEN", "")).strip()
_ADMIN_RAW = os.environ.get("ADMIN_ID") or _ENV.get("ADMIN_ID") or "0"
try:
    ADMIN_ID = int(_ADMIN_RAW)
except ValueError:
    ADMIN_ID = 0

VERSION = "1.4.1"
MAX_TELEGRAM_ID = (1 << 52) - 1

# ---- 默认设置（全部可在后台改） ----
DEFAULT_SETTINGS = {
    "live_mode": True,              # 实时监听：一轮扫完歇几秒就接着扫
    "live_gap": 5,                  # 实时模式下轮与轮之间歇几秒
    "scan_interval": 30,            # 分钟（关闭实时监听时使用）
    "min_ton": 10,                  # 播报下限
    "max_ton": 100,                 # 播报上限
    "preload_concurrency": 16,      # 预加载/枚举并发
    "preload_enabled": True,        # 启动预加载
    "backfill_enabled": True,       # 每日补漏
    "backfill_days": 3,             # 补漏周期（天）
    "rank_enabled": True,
    "rank_times": ["09:00", "21:00"],
    "rank_top": 10,
    "use_custom_emoji": True,       # 高级会员自定义表情
    "emoji_ids": {},                # 自定义表情 id 覆盖
    "admins": [],                   # 额外管理员 id 列表
    "channel_link": "https://t.me/GGyonghu",  # 面板「播报频道」按钮链接
    "welcome_image": "",            # /start 欢迎图 file_id（空 = 纯文字）
    "force_join_enabled": True,
    "force_join_chat": "",          # @channel 或 -100xxxx
    "events": {
        "new_auction": True,
        "word_new": True,
        "bid_up": True,
        "sold": True,
        "ended": True,
        "to_sale": True,
        "buy_added": True,
        "soon": True,
    },
    "soon_marks": ["3h", "2h", "30m", "10m"],
    "test_mode": False,
}


def ensure_runtime_dirs() -> None:
    for directory in (DATA_DIR, LOGS, BACKUPS):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)


def validate_environment() -> None:
    if not BOT_TOKEN:
        raise ValueError("BOT_TOKEN missing; set it in the environment or .env")
    if not 1 <= ADMIN_ID <= MAX_TELEGRAM_ID:
        raise ValueError("ADMIN_ID must be a positive Telegram user ID (at most 52 significant bits)")


def validate_setting(key: str, value, current: dict) -> None:
    """Validate all entry points, including future administrative tools."""
    if key not in DEFAULT_SETTINGS:
        raise ValueError("unknown setting: %s" % key)
    bounds = {
        "scan_interval": (1, 1440), "live_gap": (3, 600), "min_ton": (1, 100000),
        "max_ton": (1, 100000), "preload_concurrency": (1, 64),
        "backfill_days": (1, 365), "rank_top": (1, 50),
    }
    if key in bounds:
        low, high = bounds[key]
        if type(value) is not int or not low <= value <= high:
            raise ValueError("%s must be an integer in %s..%s" % (key, low, high))
    elif isinstance(DEFAULT_SETTINGS[key], bool):
        if type(value) is not bool:
            raise ValueError("%s must be a boolean" % key)
    elif key == "rank_times":
        if (not isinstance(value, list) or not 1 <= len(value) <= 24
                or any(not isinstance(t, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", t) for t in value)
                or len(set(value)) != len(value)):
            raise ValueError("rank_times must contain 1..24 unique HH:MM values")
    elif key == "admins":
        if not isinstance(value, list) or any(type(v) is not int or not 1 <= v <= MAX_TELEGRAM_ID for v in value):
            raise ValueError("admins must be a list of positive user IDs")
    elif key == "events":
        if (not isinstance(value, dict) or set(value) - set(cast(dict, DEFAULT_SETTINGS["events"]))
                or any(type(v) is not bool for v in value.values())):
            raise ValueError("events must contain known event names with boolean values")
    elif key == "soon_marks":
        if (not isinstance(value, list)
                or any(not isinstance(v, str) or v not in {"3h", "2h", "30m", "10m"} for v in value)
                or len(set(value)) != len(value)):
            raise ValueError("soon_marks must contain unique supported reminder marks")
    elif key == "emoji_ids":
        if (not isinstance(value, dict) or any(
                not isinstance(k, str) or not isinstance(v, str) or not re.fullmatch(r"[0-9]{1,22}", v)
                for k, v in value.items())):
            raise ValueError("emoji_ids must map names to numeric string IDs")
    elif key == "welcome_image":
        if not isinstance(value, str) or len(value) > 500:
            raise ValueError("welcome_image must be a Telegram file_id string")
    elif key == "channel_link":
        if not isinstance(value, str) or len(value) > 200 or (
                value and not re.fullmatch(r"https://(t\.me|telegram\.me)/[A-Za-z0-9_+/-]{2,64}", value)):
            raise ValueError("channel_link must be a https://t.me/... link")
    elif key == "force_join_chat":
        if not isinstance(value, str) or (value and not re.fullmatch(r"@[A-Za-z][A-Za-z0-9_]{3,31}|-?[1-9][0-9]{0,15}", value)):
            raise ValueError("force_join_chat must be a Telegram chat ID or @username")
        if value and not value.startswith("@") and abs(int(value)) > MAX_TELEGRAM_ID:
            raise ValueError("force_join_chat is outside the Telegram chat ID range")
    if key == "min_ton" and value > current["max_ton"]:
        raise ValueError("最低价不能高于最高价")
    if key == "max_ton" and value < current["min_ton"]:
        raise ValueError("最高价不能低于最低价")
