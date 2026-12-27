# -*- coding: utf-8 -*-
"""用户端回调：拍卖/真词/快结束列表、榜单、详情与帮助。"""
from __future__ import annotations

import asyncio

from telegram import InlineKeyboardMarkup
from telegram.constants import ParseMode

from . import poster, text as T
from .pages_user import (LINK, PAGE, help_text, home_kb, home_text, item_caption,
                         list_page_kb, list_page_text, q_auctions, q_ranks)
from .ui import answer, btn, edit_text, url_btn

TITLES = {"au": "🔥 当前拍卖", "wd": "⭐ 真词拍卖", "sn": "⏰ 快结束"}


async def handle(q, context, db, uid: int, data: str, admin: bool = False) -> None:
    if data == "m:chk":
        await answer(q, "已通过检查")
        await edit_text(q, home_text(db), home_kb(db, uid))
        return
    if data == "m:h":
        await answer(q)
        await edit_text(q, home_text(db), home_kb(db, uid))
        return
    if data.startswith(("m:au:", "m:wd:", "m:sn:")):
        await answer(q)
        _, kind, page_raw = data.split(":", 2)
        page = int(page_raw)
        title = TITLES[kind]
        rows, total = q_auctions(db, word=(kind == "wd"), soon=(kind == "sn"), page=page)
        last_page = max(0, (total - 1) // PAGE)
        if page > last_page:
            page = last_page
            rows, total = q_auctions(db, word=(kind == "wd"), soon=(kind == "sn"), page=page)
        if total == 0:
            await edit_text(q, "%s · 现在没有符合条件的拍卖" % title,
                            InlineKeyboardMarkup([[btn("🔙 主菜单", "m:h")]]))
            return
        await edit_text(q, list_page_text(title, total, page), list_page_kb(rows, total, page, "m:" + kind))
        return
    if data == "m:rk":
        await answer(q)
        kb = InlineKeyboardMarkup([
            [btn("💰 拍卖最低出价榜", "m:r1:0")],
            [btn("⭐ 真词拍卖榜", "m:r2:0")],
            [btn("🔙 主菜单", "m:h")],
        ])
        await edit_text(q, "<b>🏆 榜单</b>\n\n选一个：", kb)
        return
    if data.startswith(("m:r1:", "m:r2:")):
        await answer(q)
        which = data.split(":")[1]
        r1, r2 = q_ranks(db)
        rows = r1 if which == "r1" else r2
        title = "💰 拍卖最低出价榜" if which == "r1" else "⭐ 真词拍卖榜"
        if not rows:
            await edit_text(q, title + " · 暂无数据", InlineKeyboardMarkup([[btn("🔙 主菜单", "m:h")]]))
            return
        kb_rows = []
        for i, r in enumerate(rows):
            kb_rows.append([btn("%d. @%s · %s TON" % (
                i + 1, r["name"], T.fmt_ton(r["minbid"])), "m:it:" + r["name"])])
        kb_rows.append([btn("🔙 主菜单", "m:h")])
        await edit_text(q, "<b>%s</b> · TOP %d" % (title, len(rows)), InlineKeyboardMarkup(kb_rows))
        return
    if data.startswith("m:it:"):
        name = data[5:]
        r = db.get_name(name)
        if r is None:
            await answer(q, "库里没有这个名字", alert=True)
            return
        await answer(q)
        img = await asyncio.to_thread(poster.render, name)
        await context.bot.send_photo(
            chat_id=q.message.chat.id, photo=img, caption=item_caption(r),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[url_btn("🛒 去 Fragment 看", LINK % name)]]))
        return
    if data == "m:hp":
        await answer(q)
        await edit_text(q, help_text(db), InlineKeyboardMarkup([[btn("🔙 主菜单", "m:h")]]))
        return
    await answer(q)
