# -*- coding: utf-8 -*-
"""命令：/start /admin /help。"""
from __future__ import annotations

import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from . import force_join, input_state
from .auth import is_admin
from .pages_admin import adm_home_kb, adm_home_text
from .pages_user import help_text, home_kb, home_text
from .ui import BLOCKED_TEXT, ice

log = logging.getLogger(__name__)


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or not update.effective_chat or not update.message:
        return
    if update.effective_chat.type != "private":
        return
    db = context.bot_data["db"]
    uid = update.effective_user.id
    input_state.clear_input(context, uid)
    db.touch_user(uid, update.effective_user.username or "")
    if not is_admin(uid, db):
        if db.is_user_blocked(uid):
            await update.message.reply_text(BLOCKED_TEXT)
            return
        ok, miss = await force_join.check(context.bot, db, uid)
        if not ok:
            txt, kb = force_join.gate_text(miss, db)
            await update.message.reply_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
            return
    text, kb = ice(home_text(db)), home_kb(db, uid)
    photo = (db.settings().get("welcome_image") or "").strip()
    if photo:
        try:
            await update.message.reply_photo(photo=photo, caption=text, parse_mode=ParseMode.HTML,
                                             reply_markup=kb)
            return
        except TelegramError as exc:
            log.warning("welcome image failed (%s); falling back to text", exc)
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or not update.effective_chat or not update.message or update.effective_chat.type != "private":
        return
    db = context.bot_data["db"]
    uid = update.effective_user.id
    if not is_admin(uid, db):
        await update.message.reply_text("⛔ 没有权限")
        return
    input_state.clear_input(context, uid)
    await update.message.reply_text(ice(adm_home_text(db, context.bot_data.get("scanner"))),
                                    parse_mode=ParseMode.HTML, reply_markup=adm_home_kb())


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_chat or not update.message or update.effective_chat.type != "private":
        return
    db = context.bot_data["db"]
    uid = update.effective_user.id if update.effective_user else 0
    if uid and not is_admin(uid, db) and db.is_user_blocked(uid):
        await update.message.reply_text(BLOCKED_TEXT)
        return
    await update.message.reply_text(help_text(db), parse_mode=ParseMode.HTML)
