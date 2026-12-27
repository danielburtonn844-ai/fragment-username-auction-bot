# -*- coding: utf-8 -*-
"""用户端页面：首页、拍卖列表、榜单、详情文案与帮助。"""
from __future__ import annotations

import datetime

from telegram import InlineKeyboardMarkup

from . import text as T
from .auth import is_admin
from .pinyin import word_text
from .ui import btn, ice, url_btn

TZ = datetime.timezone(datetime.timedelta(hours=8))
PAGE = 10
LINK = "https://fragment.com/username/%s"


def range_filter(db):
    st = db.settings()
    return st["min_ton"], st["max_ton"]


def q_auctions(db, word: bool = False, soon: bool = False, page: int = 0):
    lo, hi = range_filter(db)
    where = "status='On auction' AND minbid BETWEEN ? AND ?"
    args: list = [lo, hi]
    if word:
        where += " AND is_word=1"
    order = "end_at ASC" if soon else "minbid ASC, name ASC"
    if soon:
        where += " AND end_at != ''"
    total = db.conn.execute("SELECT COUNT(*) c FROM names WHERE " + where, args).fetchone()["c"]
    rows = db.conn.execute(
        "SELECT * FROM names WHERE " + where + " ORDER BY " + order + " LIMIT ? OFFSET ?",
        args + [PAGE, page * PAGE],
    ).fetchall()
    return rows, total


def q_ranks(db):
    lo, hi = range_filter(db)
    top = int(db.settings().get("rank_top") or 10)
    r1 = db.conn.execute(
        "SELECT * FROM names WHERE status='On auction' AND minbid BETWEEN ? AND ?"
        " ORDER BY minbid ASC, name ASC LIMIT ?", (lo, hi, top)).fetchall()
    r2 = db.conn.execute(
        "SELECT * FROM names WHERE status='On auction' AND is_word=1 AND minbid BETWEEN ? AND ?"
        " ORDER BY minbid ASC, name ASC LIMIT ?", (lo, hi, top)).fetchall()
    return r1, r2


def home_kb(db, uid: int) -> InlineKeyboardMarkup:
    rows = [
        [btn("🔥 当前拍卖", "m:au:0"), btn("⭐ 真词拍卖", "m:wd:0")],
        [btn("🏆 榜单", "m:rk"), btn("⏰ 快结束", "m:sn:0")],
        [btn("ℹ️ 帮助", "m:hp")],
    ]
    if is_admin(uid, db):
        rows.append([btn("🛠 管理后台", "a:h")])
    link = (db.settings().get("channel_link") or "").strip() or "https://t.me/GGyonghu"
    rows.append([url_btn("📢 播报频道", link)])
    return InlineKeyboardMarkup(rows)


def home_text(db) -> str:
    st = db.settings()
    lo, hi = st["min_ton"], st["max_ton"]
    c = db.conn.execute("SELECT COUNT(*) c FROM names WHERE status='On auction' AND minbid BETWEEN ? AND ?",
                        (lo, hi)).fetchone()["c"]
    w = db.conn.execute("SELECT COUNT(*) c FROM names WHERE status='On auction' AND is_word=1 AND minbid BETWEEN ? AND ?",
                        (lo, hi)).fetchone()["c"]
    last = db.conn.execute("SELECT ts, duration_ms FROM scans WHERE kind='fast' ORDER BY id DESC LIMIT 1").fetchone()
    lt = datetime.datetime.fromtimestamp(last["ts"], TZ).strftime("%H:%M") if last else "—"
    return ice((
        "<b>@jinianai · 双拼拍卖播报</b>\n\n"
        "📡 %s\n"
        "🔥 当前在拍 <b>%d</b> 场（%s–%s TON）· 真词 <b>%d</b> 场\n"
        "🕒 最近扫描 %s\n\n"
        "点下面按钮看数据 👇" % (
            ("实时监听中 · 有新的马上播报") if st.get("live_mode", True)
            else ("每 %d 分钟扫一轮" % st["scan_interval"]), c, T.fmt_ton(lo), T.fmt_ton(hi), w, lt)
    ))


def help_text(db) -> str:
    st = db.settings()
    return ice((
        "<b>ℹ️ 帮助</b>\n\n"
        "这是 Fragment 双拼拍卖播报机器人。\n\n"
        "• /start 打开按钮面板\n"
        "• 私聊：点按钮看当前拍卖 / 真词拍卖 / 榜单 / 快结束\n"
        "• 群 / 频道：%s\n"
        "• 播报范围：%s–%s TON 的双拼拍卖\n"
        "• 数据来源：fragment.com\n\n"
        "有新拍卖、出价新高、成交、快结束，都会带 16:9 海报播出来。"
    ) % (("实时监听，有新拍卖马上播"), T.fmt_ton(st["min_ton"]), T.fmt_ton(st["max_ton"])))


def list_page_text(title: str, total: int, page: int) -> str:
    pages = max(1, (total + PAGE - 1) // PAGE)
    return "<b>%s</b> · 第 %d/%d 页 · 共 %d 场" % (title, page + 1, pages, total)


def list_page_kb(rows, total: int, page: int, prefix: str) -> InlineKeyboardMarkup:
    kb_rows = []
    for i, r in enumerate(rows):
        label = "%d. @%s · %s TON" % (page * PAGE + i + 1, r["name"], T.fmt_ton(r["minbid"]))
        if r["is_word"]:
            label += " ⭐"
        kb_rows.append([btn(label[:60], "m:it:" + r["name"])])
    nav = []
    if page > 0:
        nav.append(btn("⬅️ 上一页", "%s:%d" % (prefix, page - 1)))
    if (page + 1) * PAGE < total:
        nav.append(btn("下一页 ➡️", "%s:%d" % (prefix, page + 1)))
    if nav:
        kb_rows.append(nav)
    kb_rows.append([btn("🔙 主菜单", "m:h")])
    return InlineKeyboardMarkup(kb_rows)


def item_caption(r) -> str:
    name = r["name"]
    lines = ["<code>@%s</code>" % T.h(name)]
    lines.append("🔥 拍卖中 · 最低出价 <b>%s TON</b>" % T.fmt_ton(r["minbid"]))
    if r["buy"]:
        lines.append("🏷 一口价 <b>%s TON</b>" % T.fmt_ton(r["buy"]))
    if r["is_word"]:
        lines.append("⭐ 真词 <b>%s</b>" % T.h(word_text(name)))
    if r["py"]:
        lines.append("🔤 " + T.h(r["py"]))
    if r["end_at"]:
        lines.append("⏰ 剩 " + T.left_text(r["end_at"]))
    return "\n".join(lines)
