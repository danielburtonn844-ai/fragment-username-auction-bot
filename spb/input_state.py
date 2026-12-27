# -*- coding: utf-8 -*-
"""私聊输入状态：存于 bot_data，600 秒自动过期。"""
from __future__ import annotations

import time

TTL = 600


def set_input(context, uid: int, value: str, now: float | None = None) -> None:
    states = context.bot_data.setdefault("input_state", {})
    tick = time.monotonic() if now is None else now
    for old_uid, entry in list(states.items()):
        if not isinstance(entry, tuple) or len(entry) != 2 or entry[1] <= tick:
            states.pop(old_uid, None)
    states[uid] = (value, tick + TTL)


def get_input(context, uid: int, now: float | None = None) -> str | None:
    states = context.bot_data.setdefault("input_state", {})
    tick = time.monotonic() if now is None else now
    entry = states.get(uid)
    if not isinstance(entry, tuple) or len(entry) != 2 or entry[1] <= tick:
        states.pop(uid, None)
        return None
    return entry[0]


def clear_input(context, uid: int) -> None:
    context.bot_data.setdefault("input_state", {}).pop(uid, None)
