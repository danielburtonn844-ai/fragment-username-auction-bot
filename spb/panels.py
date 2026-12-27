# -*- coding: utf-8 -*-
"""私聊按钮面板入口：白名单、权限/封禁/强制关注闸门与兼容导出。

用户端与管理端页面/回调已拆分到 pages_user / pages_admin / cb_user / cb_admin，
本模块保留原有公开函数签名，供入口、命令与既有调用方继续使用。
"""
from __future__ import annotations

import re
import time

from telegram import Update
from telegram.error import BadRequest
from telegram.ext import ContextTypes

from . import cb_admin, cb_user, force_join, input_state
from .auth import is_admin
from .pages_admin import adm_home_kb, adm_home_text
from .pages_user import help_text, home_kb, home_text, item_caption, q_auctions, q_ranks
from .ui import BLOCKED_TEXT, answer, btn, edit_text, ice, url_btn

__all__ = [
    "BLOCKED_TEXT", "adm_home_kb", "adm_home_text", "btn", "get_input_state",
    "help_text", "home_kb", "home_text", "ice", "is_admin", "item_caption",
    "on_callback", "q_auctions", "q_ranks", "set_input_state", "url_btn",
]


def set_input_state(context, uid: int, value: str) -> None:
    input_state.set_input(context, uid, value, now=time.monotonic())


def get_input_state(context, uid: int) -> str | None:
    return input_state.get_input(context, uid, now=time.monotonic())


_STATIC_CALLBACKS = frozenset({
    "m:h", "m:rk", "m:hp", "m:chk",
    "a:h", "a:scan", "a:push", "a:set", "a:set:bf", "a:set:sn", "a:set:mn", "a:set:mx",
    "a:set:lv", "a:set:ch", "a:set:wc",
    "a:tg", "a:tg:ab", "a:tg:ar", "a:rk", "a:rk:e", "a:rk:t",
    "a:fj", "a:fj:a", "a:fj:e", "a:fj:t", "a:tst", "a:lg",
    "a:user", "a:us", "a:adm", "a:admadd", "a:logs", "a:backup",
})
_DYNAMIC_CALLBACKS = re.compile(
    r"m:(?:au|wd|sn):[0-9]{1,6}"
    r"|m:r[12]:0"
    r"|m:it:[A-Za-z0-9_]{1,32}"
    r"|a:(?:tg|fj|user|logs):p:[0-9]{1,6}"
    r"|a:set:iv:(?:5|10|15|30|60|120)"
    r"|a:set:pc:(?:8|16|24)"
    r"|a:set:bd:(?:3|7)"
    r"|a:set:lg:(?:10|20|30|60)"
    r"|a:(?:tg|fj):d:(?:-?[1-9][0-9]{0,19}|@[A-Za-z][A-Za-z0-9_]{3,31})"
    r"|a:tg:t:(?:-?[1-9][0-9]{0,19}|@[A-Za-z][A-Za-z0-9_]{3,31})"
    r"|a:ud:[1-9][0-9]{0,15}"
    r"|a:uban:[1-9][0-9]{0,15}"
    r"|a:admdel:[1-9][0-9]{0,15}"
)


def _valid_callback(data: str) -> bool:
    return data in _STATIC_CALLBACKS or bool(_DYNAMIC_CALLBACKS.fullmatch(data))


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        await _dispatch_callback(update, context)
    except BadRequest as exc:
        # 双击同一个按钮的结果已经显示，无需把正常幂等操作报为全局异常。
        if "message is not modified" not in str(exc).lower():
            raise


async def _dispatch_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q is None:
        return
    if not q.message or getattr(q.message.chat, "type", None) != "private":
        await answer(q, "请私聊机器人使用面板", alert=True)
        return
    db = context.bot_data["db"]
    uid = q.from_user.id
    data = q.data or ""
    if not isinstance(data, str) or not _valid_callback(data):
        await answer(q, "按钮已失效，请重新发送 /start", alert=True)
        return
    # 点任何按钮都放弃未完成的输入；随后进入输入流程的回调会重新设置状态。
    input_state.clear_input(context, uid)
    if data.startswith("a:"):
        if not is_admin(uid, db):
            await answer(q, "⛔ 没有权限", alert=True)
            return
        await cb_admin.handle(q, context, data)
        return
    admin = is_admin(uid, db)
    if not admin:
        db.touch_user(uid, getattr(q.from_user, "username", "") or "")
        if db.is_user_blocked(uid):
            await answer(q, "🚫 您的账号已被限制使用", alert=True)
            await edit_text(q, BLOCKED_TEXT)
            return
        if data == "m:chk":
            force_join.invalidate(uid)
        ok, miss = await force_join.check(context.bot, db, uid)
        if not ok:
            txt, kb = force_join.gate_text(miss, db)
            await answer(q, "请先关注频道", alert=data == "m:chk")
            await edit_text(q, txt, kb)
            return
    await cb_user.handle(q, context, db, uid, data, admin=admin)
