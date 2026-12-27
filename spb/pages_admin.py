# -*- coding: utf-8 -*-
"""管理后台页面：概览/设置/目标/榜单/强制关注/用户/管理员/日志。"""
from __future__ import annotations

import datetime

from telegram import InlineKeyboardMarkup

from . import config, text as T
from .auth import is_admin
from .pagination import clamp_page, page_nav, slice_page
from .ui import btn, ice
from .text import fmt_ton

TZ = datetime.timezone(datetime.timedelta(hours=8))
ADMIN_PAGE = 20
USER_PAGE = 15
LOG_PAGE = 12


def fmt_ts(ts) -> str:
    if not ts:
        return "—"
    try:
        return datetime.datetime.fromtimestamp(int(ts), TZ).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError, OverflowError):
        return "—"


def _display_user(row) -> str:
    username = (row["username"] or "").strip()
    return ("@" + username) if username else str(row["user_id"])


# ---------------- 管理后台首页 ----------------
def adm_home_text(db, scanner) -> str:
    st = db.settings()
    lo, hi = st["min_ton"], st["max_ton"]
    n_all = db.conn.execute("SELECT COUNT(*) c FROM names").fetchone()["c"]
    n_au = db.conn.execute("SELECT COUNT(*) c FROM names WHERE status='On auction'").fetchone()["c"]
    n_w = db.conn.execute("SELECT COUNT(*) c FROM names WHERE status='On auction' AND is_word=1").fetchone()["c"]
    last = db.conn.execute("SELECT * FROM scans WHERE kind='fast' ORDER BY id DESC LIMIT 1").fetchone()
    lt = datetime.datetime.fromtimestamp(last["ts"], TZ).strftime("%m-%d %H:%M") if last else "—"
    lms = ("%.0f 秒" % (last["duration_ms"] / 1000)) if last else "—"
    tg = len(db.targets("broadcast"))
    tr = len(db.targets("rank"))
    st_sc = scanner.state if scanner else {}
    if st_sc.get("running"):
        scan = "扫描中… %s" % st_sc.get("kind", "")
    else:
        scan = "空闲"
    # 预加载进度（损坏值不阻断管理面板打开）
    ps = {}
    for r in db.conn.execute("SELECT k,v FROM preload_state"):
        ps[r["k"]] = r["v"]
    try:
        idx = int(ps.get("idx", 0) or 0)
    except (TypeError, ValueError):
        idx = 0
    seeded = ps.get("seeded", "0") == "1"
    day_start = int(datetime.datetime.now(TZ).replace(
        hour=0, minute=0, second=0, microsecond=0).timestamp())
    lines = [
        "<b>🛠 管理后台</b>",
        "",
        "📊 双拼库 %d 个（在拍 %d · 真词在拍 %d）" % (n_all, n_au, n_w),
        "🔍 上次扫描 %s（%s）· %s" % (lt, lms, scan),
        "📦 预加载 %s · %d / 95055" % ("已完成" if seeded else "进行中", idx),
        "📡 %s · 💰 %s–%s TON" % (
            ("实时监听（每轮歇 %d 秒）" % st.get("live_gap", 20)) if st.get("live_mode", True)
            else ("扫描间隔 %d 分钟" % st["scan_interval"]), fmt_ton(lo), fmt_ton(hi)),
        "🎯 播报目标 %d · 榜单目标 %d" % (tg, tr),
        "👤 用户 %d（封禁 %d · 今日活跃 %d）" % (
            db.count_users(), db.count_blocked_users(), db.count_users_active_since(day_start)),
        "🚪 强制关注：%s（%d 个频道）" % (
            "开" if st.get("force_join_enabled") else "关", len(db.force_join_list())),
    ]
    try:
        sent_today = db.conn.execute(
            "SELECT COUNT(*) c FROM broadcast_log WHERE ok=1 AND ts>=?", (day_start,)).fetchone()["c"]
        pending = db.conn.execute("SELECT COUNT(*) c FROM events WHERE sent=0").fetchone()["c"]
        lines.append("📢 今日已播 %d 条 · 待播 %d 条" % (sent_today, pending))
    except Exception:
        pass
    return ice("\n".join(lines))


def adm_home_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [btn("🔍 立即扫描", "a:scan"), btn("📤 全量推送", "a:push"), btn("🧪 测试播报", "a:tst")],
        [btn("⚙️ 设置", "a:set"), btn("🎯 播报目标", "a:tg"), btn("🏆 榜单设置", "a:rk")],
        [btn("🚪 强制关注", "a:fj"), btn("👤 用户管理", "a:user"), btn("🛡 管理员", "a:adm")],
        [btn("📜 操作日志", "a:logs"), btn("💾 数据备份", "a:backup"), btn("📊 最近扫描", "a:lg")],
        [btn("🏠 主菜单", "m:h")],
    ])


# ---------------- 设置 ----------------
def adm_set_text(db) -> str:
    st = db.settings()
    return ice((
        "<b>⚙️ 设置</b>\n\n"
        "📡 实时监听：<b>%s</b>%s\n"
        "💰 价格区间：<b>%s – %s</b> TON\n"
        "⚡ 预加载并发：<b>%d</b>\n"
        "📦 补漏扫描：<b>%s</b>（每 %d 天一轮）\n"
        "⏰ 快结束提醒：<b>%s</b>（3h / 2h / 30m / 10m）\n"
        "📢 播报频道按钮：%s\n"
        "🖼 欢迎图：%s" % (
            "开" if st.get("live_mode", True) else "关",
            ("（每轮歇 %d 秒）" % st.get("live_gap", 20)) if st.get("live_mode", True)
            else ("（每 %d 分钟一轮）" % st["scan_interval"]),
            fmt_ton(st["min_ton"]), fmt_ton(st["max_ton"]), st["preload_concurrency"],
            "开" if st["backfill_enabled"] else "关", st["backfill_days"],
            "开" if st["events"].get("soon", True) else "关",
            T.h(st.get("channel_link") or "https://t.me/GGyonghu"),
            "✅ 已设置" if (st.get("welcome_image") or "").strip() else "❌ 未设置")
    ))


def adm_set_kb(db) -> InlineKeyboardMarkup:
    st = db.settings()
    live = st.get("live_mode", True)
    r0 = [btn("📡 实时监听：" + ("开" if live else "关"), "a:set:lv")]
    r1 = [btn(("间隔 %d秒" % x) + (" ✅" if live and st.get("live_gap", 20) == x else ""),
              "a:set:lg:%d" % x) for x in (10, 20, 30, 60)]
    r2 = [btn(("%d分" % x) + (" ✅" if (not live) and st["scan_interval"] == x else ""),
              "a:set:iv:%d" % x) for x in (10, 30, 60, 120)]
    r3 = [btn("改最低", "a:set:mn"), btn("改最高", "a:set:mx")]
    r4 = [btn("并发 %d" % x, "a:set:pc:%d" % x) for x in (8, 16, 24)]
    r5 = [btn("补漏：" + ("开" if st["backfill_enabled"] else "关"), "a:set:bf"),
          btn("3天", "a:set:bd:3"), btn("7天", "a:set:bd:7")]
    r6 = [btn("快结束提醒：" + ("开" if st["events"].get("soon", True) else "关"), "a:set:sn")]
    r7 = [btn("📢 改播报频道链接", "a:set:ch"), btn("🖼 改欢迎图", "a:set:wc")]
    r8 = [btn("🔙 返回", "a:h")]
    return InlineKeyboardMarkup([r0, r1, r2, r3, r4, r5, r6, r7, r8])


# ---------------- 播报目标 ----------------
def tg_text(db, page: int = 0) -> str:
    lines = ["<b>🎯 播报目标</b>", ""]
    rows, total, page, pages = slice_page(db.targets(), page, ADMIN_PAGE)
    lines.append("第 %d/%d 页 · 共 %d 个" % (page + 1, pages, total))
    if not rows:
        lines.append("还没有播报目标。点下面「添加」把群/频道绑上来。")
    for r in rows:
        kind = {"broadcast": "播报", "rank": "榜单", "both": "播报+榜单"}.get(r["kind"], "未知用途")
        lines.append("%s %s · <code>%s</code> · %s" % (
            "🟢" if r["enabled"] else "🔴", T.h((r["title"] or r["chat_id"])[:80]), T.h(r["chat_id"]), kind))
    return ice("\n".join(lines))


def tg_kb(db, page: int = 0) -> InlineKeyboardMarkup:
    rows = [[btn("➕ 加播报目标", "a:tg:ab"), btn("➕ 加榜单目标", "a:tg:ar")]]
    entries, _, page, pages = slice_page(db.targets(), page, ADMIN_PAGE)
    for r in entries:
        rows.append([btn(("🟢 " if r["enabled"] else "🔴 ") + (r["title"] or r["chat_id"])[:24], "a:tg:t:" + r["chat_id"]),
                     btn("🗑", "a:tg:d:" + r["chat_id"])])
    rows.extend(page_nav(page, pages, "a:tg"))
    rows.append([btn("🔙 返回", "a:h")])
    return InlineKeyboardMarkup(rows)


# ---------------- 榜单 ----------------
def rk_text(db) -> str:
    st = db.settings()
    return ice((
        "<b>🏆 榜单设置</b>\n\n"
        "状态：<b>%s</b>\n时间：<b>%s</b>\n每榜条数：<b>%d</b>\n\n"
        "每轮发 2 个榜：拍卖最低出价榜、真词拍卖榜。每条单独一条消息。" % (
            "开" if st["rank_enabled"] else "关",
            T.h(" / ".join(st.get("rank_times") or [])),
            st.get("rank_top") or 10)))


def rk_kb(db) -> InlineKeyboardMarkup:
    st = db.settings()
    return InlineKeyboardMarkup([
        [btn("榜单：%s" % ("开" if st["rank_enabled"] else "关"), "a:rk:e")],
        [btn("改时间", "a:rk:t")],
        [btn("🔙 返回", "a:h")],
    ])


# ---------------- 强制关注 ----------------
def fj_text(db, page: int = 0) -> str:
    st = db.settings()
    lines = ["<b>🚪 强制关注（私聊）</b>", "",
             "状态：<b>%s</b>" % ("开" if st["force_join_enabled"] else "关")]
    entries, total, page, pages = slice_page(db.force_join_list(), page, ADMIN_PAGE)
    lines.append("第 %d/%d 页 · 共 %d 个" % (page + 1, pages, total))
    for r in entries:
        lines.append("📢 %s · <code>%s</code>" % (T.h((r["title"] or r["chat_id"])[:80]), T.h(r["chat_id"])))
        extra = []
        if r["username"]:
            extra.append("@" + T.h(str(r["username"]).lstrip("@")))
        if r["invite_link"]:
            extra.append("邀请链接已保存")
        if extra:
            lines.append("　└ " + " · ".join(extra))
    if not total:
        lines.append("还没有频道。添加前请先把机器人设为频道管理员，否则无法检测关注状态。")
    return ice("\n".join(lines))


def fj_kb(db, page: int = 0) -> InlineKeyboardMarkup:
    st = db.settings()
    rows = [[btn("➕ 添加频道", "a:fj:a"), btn("🤖 检测机器人权限", "a:fj:t")],
            [btn("强制关注：%s" % ("开" if st["force_join_enabled"] else "关"), "a:fj:e")]]
    entries, _, page, pages = slice_page(db.force_join_list(), page, ADMIN_PAGE)
    for r in entries:
        rows.append([btn("🗑 " + (r["title"] or r["chat_id"])[:24], "a:fj:d:" + r["chat_id"])])
    rows.extend(page_nav(page, pages, "a:fj"))
    rows.append([btn("🔙 返回", "a:h")])
    return InlineKeyboardMarkup(rows)


# ---------------- 用户管理 ----------------
def user_list_text(db, page: int = 0) -> str:
    total = db.count_users()
    page, pages = clamp_page(page, total, USER_PAGE)
    rows = db.list_users(USER_PAGE, page * USER_PAGE) if total else []
    lines = [
        "<b>👤 用户管理</b>（共 %d 人 · 封禁 %d） · 第 %d/%d 页" % (
            total, db.count_blocked_users(), page + 1, pages),
        "",
    ]
    if not rows:
        lines.append("暂无用户。用户私聊 /start 后会自动建档。")
    for r in rows:
        lines.append("%s <b>%s</b> · <code>%s</code> · 最近 %s" % (
            "🚫" if r["blocked"] else "👤", T.h(_display_user(r)[:40]),
            r["user_id"], fmt_ts(r["last_seen"])))
    return ice("\n".join(lines))


def user_list_kb(db, page: int = 0) -> InlineKeyboardMarkup:
    total = db.count_users()
    page, pages = clamp_page(page, total, USER_PAGE)
    rows = db.list_users(USER_PAGE, page * USER_PAGE) if total else []
    kb_rows = []
    for r in rows:
        label = ("🚫 " if r["blocked"] else "👤 ") + _display_user(r)
        kb_rows.append([btn(label[:42], "a:ud:%d" % r["user_id"])])
    kb_rows.extend(page_nav(page, pages, "a:user"))
    kb_rows.append([btn("🔍 搜索用户", "a:us"), btn("⬅️ 返回", "a:h")])
    return InlineKeyboardMarkup(kb_rows)


def user_detail(db, uid: int):
    r = db.get_user(uid)
    if r is None:
        return "❌ 用户不存在", InlineKeyboardMarkup([[btn("⬅️ 返回用户列表", "a:user")]])
    admin = is_admin(uid, db)
    lines = [
        "<b>👤 用户详情</b>",
        "",
        "ID：<code>%s</code>" % r["user_id"],
        "用户名：%s" % (T.h("@" + r["username"]) if r["username"] else "无"),
        "身份：%s" % ("🛡 管理员" if admin else "👤 普通用户"),
        "状态：%s" % ("🚫 已封禁" if r["blocked"] else "✅ 正常"),
        "首次使用：<code>%s</code>" % fmt_ts(r["first_seen"]),
        "最近活跃：<code>%s</code>" % fmt_ts(r["last_seen"]),
    ]
    buttons = []
    if not admin:
        buttons.append([btn("🔓 解封" if r["blocked"] else "🚫 封禁", "a:uban:%d" % uid)])
    buttons.append([btn("⬅️ 返回用户列表", "a:user")])
    return "\n".join(lines), InlineKeyboardMarkup(buttons)


def user_search_result(rows) -> tuple[str, InlineKeyboardMarkup]:
    lines = ["<b>🔍 搜索结果</b>（%d 条）" % len(rows), ""]
    kb_rows = []
    for r in rows:
        name = _display_user(r)
        lines.append("%s <b>%s</b> · <code>%s</code> · %s" % (
            "🚫" if r["blocked"] else "👤", T.h(name[:40]), r["user_id"],
            "已封禁" if r["blocked"] else "正常"))
        kb_rows.append([btn(("🚫 " if r["blocked"] else "👤 ") + name[:36], "a:ud:%d" % r["user_id"])])
    kb_rows.append([btn("⬅️ 返回用户列表", "a:user")])
    return "\n".join(lines), InlineKeyboardMarkup(kb_rows)


# ---------------- 管理员管理 ----------------
def admins_text(db) -> str:
    admins = db.settings().get("admins") or []
    lines = [
        "<b>🛡 管理员</b>",
        "",
        "👑 主管理员：<code>%d</code>（ADMIN_ID，不可移除）" % config.ADMIN_ID,
    ]
    if not admins:
        lines.append("暂无追加管理员。")
    for uid in admins:
        row = db.get_user(uid)
        username = (" · @" + T.h(row["username"])) if row and row["username"] else ""
        lines.append("🛡 <code>%d</code>%s" % (uid, username))
    return ice("\n".join(lines))


def admins_kb(db) -> InlineKeyboardMarkup:
    admins = db.settings().get("admins") or []
    rows = [[btn("🗑 移除 %d" % uid, "a:admdel:%d" % uid)] for uid in admins]
    rows.append([btn("➕ 添加管理员", "a:admadd"), btn("⬅️ 返回", "a:h")])
    return InlineKeyboardMarkup(rows)


# ---------------- 操作日志 ----------------
def logs_text(db, page: int = 0) -> str:
    total = db.count_audit()
    page, pages = clamp_page(page, total, LOG_PAGE)
    rows = db.list_audit(LOG_PAGE, page * LOG_PAGE) if total else []
    lines = ["<b>📜 操作日志</b>（共 %d 条） · 第 %d/%d 页" % (total, page + 1, pages), ""]
    if not rows:
        lines.append("暂无记录。改设置、加删目标、封禁用户等操作会自动留痕。")
    for r in rows:
        actor = "系统" if not r["actor"] else "<code>%s</code>" % r["actor"]
        detail = (" · " + T.h((r["detail"] or "")[:160])) if r["detail"] else ""
        lines.append("🛡 %s · %s%s\n<code>%s</code>" % (
            actor, T.h((r["action"] or "")[:60]), detail, fmt_ts(r["ts"])))
    return ice("\n".join(lines))


def logs_kb(db, page: int = 0) -> InlineKeyboardMarkup:
    total = db.count_audit()
    page, pages = clamp_page(page, total, LOG_PAGE)
    rows = page_nav(page, pages, "a:logs")
    rows.append([btn("⬅️ 返回", "a:h")])
    return InlineKeyboardMarkup(rows)


# ---------------- 最近扫描 ----------------
def scans_text(db) -> str:
    rows = db.conn.execute("SELECT * FROM scans ORDER BY id DESC LIMIT 12").fetchall()
    lines = ["<b>📜 最近扫描</b>", ""]
    for r in rows:
        ts = datetime.datetime.fromtimestamp(r["ts"], TZ).strftime("%m-%d %H:%M")
        lines.append("%s · %s · %dms · 请求%d · 行%d · 事件%d %s" % (
            ts, T.h(r["kind"] or ""), r["duration_ms"] or 0, r["requests"] or 0, r["rows"] or 0,
            r["events"] or 0, ("· " + T.h(r["error"][:160])) if r["error"] else ""))
    return ice("\n".join(lines))
