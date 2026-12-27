# -*- coding: utf-8 -*-
"""面板 UI 工具：按钮、安全编辑/应答、网格布局与统一受限文案。"""
from __future__ import annotations

import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import BadRequest

from . import text as T

log = logging.getLogger(__name__)

BLOCKED_TEXT = "🚫 您的账号已被限制使用\n\n如需恢复请联系管理员。"


def btn(label: str, data: str) -> InlineKeyboardButton:
    # 交互面板采用普通 emoji，避免 bot 无会员表情权限时连管理入口都打不开。
    return InlineKeyboardButton(label, callback_data=data)


def url_btn(label: str, url: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(label, url=url)


def ice(text: str) -> str:
    """面板兼容所有 bot；播报的会员表情仍由 Broadcaster 按设置处理。"""
    return text


def grid(items: list, cols: int = 3) -> list:
    """一维按钮列表按每行 cols 个分组，管理面板整齐不竖条。"""
    return [items[i:i + cols] for i in range(0, len(items), cols)]


async def answer(q, text: str | None = None, alert: bool = False) -> None:
    """回调应答兜底：旧消息或重复点击的 BadRequest 不打断后续渲染。"""
    try:
        if text is None:
            await q.answer()
        else:
            await q.answer(text, show_alert=alert)
    except BadRequest as exc:
        log.debug("callback answer failed: %s", exc)


async def edit_text(q, text: str, kb: InlineKeyboardMarkup | None = None) -> None:
    """就地更新面板文字；HTML 解析失败降级纯文本，重复点击直接忽略。"""
    try:
        await q.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    except BadRequest as exc:
        if "message is not modified" in str(exc).lower():
            return
        low = str(exc).lower()
        if "no text in the message to edit" in low or "there is no text" in low:
            # 欢迎图消息没有正文：改 caption 而不是 text。
            try:
                await q.edit_message_caption(caption=text, parse_mode=ParseMode.HTML, reply_markup=kb)
                return
            except BadRequest:
                return
        try:
            await q.edit_message_text(T.plain(text), reply_markup=kb)
        except BadRequest as inner:
            if "message is not modified" not in str(inner).lower():
                raise
