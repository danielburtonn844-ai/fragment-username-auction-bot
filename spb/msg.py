# -*- coding: utf-8 -*-
"""私聊管理员输入；每次写操作复核权限，输入状态十分钟后失效。"""
from __future__ import annotations

import re

from telegram import InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import ContextTypes

from . import config, force_join, input_state
from .auth import is_admin
from .pages_admin import adm_home_kb, adm_home_text, admins_kb, admins_text, user_search_result
from .ui import BLOCKED_TEXT, btn

_CHAT_REF = re.compile(r"@[A-Za-z][A-Za-z0-9_]{3,31}|-?[1-9][0-9]{0,19}")


def _extract_chat_ref(msg):
    """从转发消息或严格合法的 chat 引用里提取初始标识。"""
    origin = getattr(msg, "forward_origin", None)
    chat = (getattr(origin, "chat", None) or getattr(origin, "sender_chat", None)) if origin else None
    if chat is None:
        chat = getattr(msg, "forward_from_chat", None)
    if chat is not None:
        cid = getattr(chat, "id", 0)
        if cid:
            return str(cid), getattr(chat, "title", "") or getattr(chat, "username", "") or str(cid), getattr(chat, "username", "") or ""
    raw = (msg.text or "").strip()
    if _CHAT_REF.fullmatch(raw):
        return raw, raw, raw.lstrip("@") if raw.startswith("@") else ""
    return "", "", ""


async def _resolve_chat(bot, reference: str, join: bool = False):
    """通过 Telegram 解析成稳定数字 ID，避免 @别名 与数字 ID 重复添加。"""
    chat = await bot.get_chat(int(reference) if not reference.startswith("@") else reference)
    allowed = ("channel", "supergroup") if join else ("channel", "supergroup", "group")
    if chat.type not in allowed:
        raise ValueError("请选择群或频道" if not join else "请选择频道或超级群")
    invite = getattr(chat, "invite_link", "") or ""
    invite = getattr(invite, "invite_link", invite) or ""
    return (str(chat.id), chat.title or chat.username or str(chat.id), chat.username or "",
            str(invite)[:512])


async def _show_admin(msg, context, db):
    await msg.reply_text(adm_home_text(db, context.bot_data.get("scanner")),
                         parse_mode=ParseMode.HTML, reply_markup=adm_home_kb())


async def on_private_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """管理员发图 = 设置 /start 欢迎图（file_id 持久保存）。"""
    msg = update.message
    if not msg or not msg.photo or not update.effective_user or not update.effective_chat:
        return
    if update.effective_chat.type != "private":
        return
    db = context.bot_data["db"]
    uid = update.effective_user.id
    if not is_admin(uid, db):
        return
    if input_state.get_input(context, uid) != "set_welcome":
        await msg.reply_text("发 /start 打开面板；管理员可用 /admin")
        return
    try:
        db.set_setting("welcome_image", msg.photo[-1].file_id)
    except ValueError as exc:
        await msg.reply_text("设置失败：%s" % exc)
        return
    input_state.clear_input(context, uid)
    db.audit(uid, "改欢迎图", "已更新")
    try:
        await msg.reply_photo(photo=msg.photo[-1].file_id, caption="✅ 欢迎图已设置，/start 会先发这张图")
    except TelegramError:
        await msg.reply_text("✅ 欢迎图已设置")
    await _show_admin(msg, context, db)


async def on_private_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not update.effective_user or not update.effective_chat or update.effective_chat.type != "private":
        return
    db = context.bot_data["db"]
    uid = update.effective_user.id
    if not is_admin(uid, db):
        input_state.clear_input(context, uid)
        if db.is_user_blocked(uid):
            await msg.reply_text(BLOCKED_TEXT)
            return
        await msg.reply_text("发 /start 打开面板")
        return
    state = input_state.get_input(context, uid)
    if not state:
        await msg.reply_text("发 /start 打开面板；管理员可用 /admin")
        return

    if state in ("set_min", "set_max"):
        label = "最低价" if state == "set_min" else "最高价"
        try:
            value = int((msg.text or "").strip())
        except ValueError:
            await msg.reply_text("要一个 1–100000 的整数，再发一次")
            return
        if not 1 <= value <= 100000:
            await msg.reply_text("要一个 1–100000 的整数，再发一次")
            return
        settings = db.settings()
        if state == "set_min" and value > settings["max_ton"]:
            await msg.reply_text("最低价不能高于最高价，请先修改最高价")
            return
        if state == "set_max" and value < settings["min_ton"]:
            await msg.reply_text("最高价不能低于最低价，请先修改最低价")
            return
        db.set_setting("min_ton" if state == "set_min" else "max_ton", value)
        input_state.clear_input(context, uid)
        db.audit(uid, "改价区间", "%s=%d" % (state, value))
        await msg.reply_text("已设置 %s = %d TON" % (label, value))
        await _show_admin(msg, context, db)
        return

    if state in ("add_target_b", "add_target_r", "add_force_join"):
        cid, _, _ = _extract_chat_ref(msg)
        if not cid:
            await msg.reply_text("没识别到群/频道。请转发目标消息，或发 @用户名 / -100xxxxxxxxxx")
            return
        try:
            cid, title, username, invite = await _resolve_chat(
                context.bot, cid, join=state == "add_force_join")
        except (TelegramError, ValueError) as exc:
            await msg.reply_text("无法读取这个群/频道，请确认标识正确且机器人可以访问。" +
                                 (str(exc) if isinstance(exc, ValueError) else ""))
            return
        # get_chat 是异步外部调用，回来后再检查管理员身份和输入是否仍有效。
        if not is_admin(uid, db) or input_state.get_input(context, uid) != state:
            input_state.clear_input(context, uid)
            await msg.reply_text("输入已失效，请重新打开管理面板")
            return
        if state == "add_force_join":
            db.add_force_join(cid, title, username, invite)
            db.set_setting("force_join_chat", cid)
            force_join.invalidate()
            db.audit(uid, "加强制关注", "%s %s" % (cid, title))
            await msg.reply_text(
                "✅ 已设置强制关注频道：%s（%s）\n"
                "请确认机器人仍是该频道管理员，可在「强制关注」页检测权限。" % (title, cid))
        else:
            kind = "broadcast" if state == "add_target_b" else "rank"
            db.add_target(cid, title, kind, uid)
            db.audit(uid, "加目标", "%s %s %s" % (kind, cid, title))
            await msg.reply_text("✅ 已添加%s目标：%s（%s）" % ("播报" if kind == "broadcast" else "榜单", title, cid))
        input_state.clear_input(context, uid)
        await _show_admin(msg, context, db)
        return

    if state == "set_channel":
        raw = (msg.text or "").strip()
        if raw.startswith("@") and re.fullmatch(r"@[A-Za-z0-9_]{2,63}", raw):
            link = "https://t.me/" + raw[1:]
        elif re.fullmatch(r"https://(t\.me|telegram\.me)/[A-Za-z0-9_+/-]{2,64}", raw):
            link = raw
        else:
            await msg.reply_text("格式不对，发 https://t.me/xxx 或 @xxx 这样")
            return
        try:
            db.set_setting("channel_link", link)
        except ValueError as exc:
            await msg.reply_text("设置失败：%s" % exc)
            return
        input_state.clear_input(context, uid)
        db.audit(uid, "改播报频道链接", link)
        await msg.reply_text("✅ 播报频道按钮链接已改为 %s" % link)
        await _show_admin(msg, context, db)
        return

    if state == "rk_time":
        parts = [part for part in re.split(r"[,，\s]+", (msg.text or "").strip()) if part]
        valid = []
        for part in parts:
            if not re.fullmatch(r"[0-9]{1,2}:[0-9]{2}", part):
                break
            hour, minute = map(int, part.split(":"))
            if not 0 <= hour < 24 or not 0 <= minute < 60:
                break
            valid.append("%02d:%02d" % (hour, minute))
        else:
            if valid and len(valid) <= 24:
                times = sorted(set(valid))
                try:
                    db.set_setting("rank_times", times)
                except ValueError as exc:
                    await msg.reply_text(str(exc))
                    return
                input_state.clear_input(context, uid)
                db.audit(uid, "榜单时间", ",".join(times))
                await msg.reply_text("✅ 榜单时间：%s" % " / ".join(times))
                return
        await msg.reply_text("格式不对，发 09:00,21:00 这样；最多 24 个时间")
        return

    if state == "user_search":
        query = (msg.text or "").strip()
        if not query:
            await msg.reply_text("请输入用户 ID 或用户名关键词")
            return
        rows = db.search_users(query, limit=10)
        input_state.clear_input(context, uid)
        if not rows:
            await msg.reply_text("🔍 未找到匹配用户", reply_markup=InlineKeyboardMarkup(
                [[btn("⬅️ 返回用户列表", "a:user")]]))
            return
        text_out, kb = user_search_result(rows)
        await msg.reply_text(text_out, parse_mode=ParseMode.HTML, reply_markup=kb)
        return

    if state == "adm_add":
        raw = (msg.text or "").strip()
        try:
            new_uid = int(raw)
        except ValueError:
            await msg.reply_text("要一个数字 Telegram ID，再发一次")
            return
        if not 1 <= new_uid <= config.MAX_TELEGRAM_ID:
            await msg.reply_text("ID 超出 Telegram 有效范围，再发一次")
            return
        admins = list(db.settings().get("admins") or [])
        if new_uid == config.ADMIN_ID:
            input_state.clear_input(context, uid)
            await msg.reply_text("该 ID 已是主管理员")
            return
        if new_uid in admins:
            input_state.clear_input(context, uid)
            await msg.reply_text("该 ID 已经在管理员列表中")
            return
        try:
            db.set_setting("admins", admins + [new_uid])
        except ValueError as exc:
            await msg.reply_text("添加失败：%s" % exc)
            return
        input_state.clear_input(context, uid)
        db.audit(uid, "添加管理员", str(new_uid))
        await msg.reply_text("✅ 已添加管理员 <code>%d</code>" % new_uid, parse_mode=ParseMode.HTML)
        await msg.reply_text(admins_text(db), parse_mode=ParseMode.HTML, reply_markup=admins_kb(db))
        return

    input_state.clear_input(context, uid)
    await msg.reply_text("输入已失效，请重新打开管理面板")
