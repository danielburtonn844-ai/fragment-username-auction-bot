# -*- coding: utf-8 -*-
"""管理端回调：扫描、设置、目标、榜单、强制关注、用户/管理员/日志/备份。"""
from __future__ import annotations

import asyncio
import logging

from telegram import InlineKeyboardMarkup
from telegram.constants import ParseMode

from . import backup, config, force_join, input_state, text as T
from .auth import is_admin
from .pages_admin import (adm_home_kb, adm_home_text, adm_set_kb, adm_set_text,
                          admins_kb, admins_text, fj_kb, fj_text, logs_kb, logs_text,
                          rk_kb, rk_text, scans_text, tg_kb, tg_text, user_detail,
                          user_list_kb, user_list_text)
from .ui import answer, btn, edit_text

log = logging.getLogger(__name__)


async def handle(q, context, data: str) -> None:
    db = context.bot_data["db"]
    scanner = context.bot_data.get("scanner")
    uid = q.from_user.id

    if data == "a:h":
        await answer(q)
        await edit_text(q, adm_home_text(db, scanner), adm_home_kb())
        return

    # ---------------- 扫描 / 推送 / 测试 ----------------
    if data == "a:scan":
        tasks = context.bot_data.setdefault("background_tasks", set())
        if any(task.get_name() == "manual_scan" and not task.done() for task in tasks):
            await answer(q, "扫描已在进行中")
            return
        await answer(q, "开始扫描…")
        db.audit(uid, "手动扫描", "触发")
        task = asyncio.create_task(_do_manual_scan(context, q), name="manual_scan")
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        return

    if data == "a:push":
        if scanner is None:
            await answer(q, "扫描器未就绪", alert=True)
            return
        n = scanner.enqueue_bulk()
        db.audit(uid, "全量推送", "%d 条" % n)
        context.bot_data["broadcaster"].wake()
        await answer(q, "已排队 %d 条" % n)
        await q.message.reply_text(
            "📤 已把 %d 条在拍拍卖排入播报队列\n按 30 条/分钟往外发，约 %d 分钟发完。"
            % (n, max(1, n // 30)), parse_mode=ParseMode.HTML)
        return

    if data == "a:tst":
        await answer(q, "发送中…")
        await _test_broadcast(context, uid)
        db.audit(uid, "测试播报", "")
        return

    if data == "a:lg":
        await answer(q)
        await edit_text(q, scans_text(db),
                        InlineKeyboardMarkup([[btn("🔙 返回", "a:h")]]))
        return

    # ---------------- 设置 ----------------
    if data == "a:set":
        await answer(q)
        await edit_text(q, adm_set_text(db), adm_set_kb(db))
        return

    if data.startswith("a:set:iv:"):
        v = int(data.split(":")[3])
        db.set_setting("scan_interval", v)
        db.audit(uid, "设置扫描间隔", str(v))
        await answer(q, "已改为 %d 分钟" % v)
        await edit_text(q, adm_set_text(db), adm_set_kb(db))
        return

    if data == "a:set:lv":
        st = db.settings()
        enabled = not st.get("live_mode", True)
        db.set_setting("live_mode", enabled)
        db.audit(uid, "切换实时监听", "开" if enabled else "关")
        await answer(q, "实时监听已%s" % ("开启" if enabled else "关闭"))
        await edit_text(q, adm_set_text(db), adm_set_kb(db))
        return

    if data.startswith("a:set:lg:"):
        v = int(data.split(":")[3])
        db.set_setting("live_gap", v)
        db.audit(uid, "设置实时监听间隔", str(v))
        await answer(q, "每轮歇 %d 秒" % v)
        await edit_text(q, adm_set_text(db), adm_set_kb(db))
        return

    if data.startswith("a:set:pc:"):
        v = int(data.split(":")[3])
        db.set_setting("preload_concurrency", v)
        db.audit(uid, "设置并发", str(v))
        await answer(q, "并发 %d" % v)
        await edit_text(q, adm_set_text(db), adm_set_kb(db))
        return

    if data == "a:set:bf":
        st = db.settings()
        enabled = not st["backfill_enabled"]
        db.set_setting("backfill_enabled", enabled)
        db.audit(uid, "切换补漏扫描", "开" if enabled else "关")
        await answer(q, "补漏已切换")
        await edit_text(q, adm_set_text(db), adm_set_kb(db))
        return

    if data.startswith("a:set:bd:"):
        v = int(data.split(":")[3])
        db.set_setting("backfill_days", v)
        db.audit(uid, "设置补漏周期", str(v))
        await answer(q, "补漏周期 %d 天" % v)
        await edit_text(q, adm_set_text(db), adm_set_kb(db))
        return

    if data == "a:set:sn":
        st = db.settings()
        ev = dict(st["events"])
        ev["soon"] = not ev.get("soon", True)
        db.set_setting("events", ev)
        db.audit(uid, "切换快结束提醒", "开" if ev["soon"] else "关")
        await answer(q, "已切换")
        await edit_text(q, adm_set_text(db), adm_set_kb(db))
        return

    if data == "a:set:wc":
        input_state.set_input(context, uid, "set_welcome")
        await answer(q)
        await q.message.reply_text("发一张图片给我，就设成 /start 的欢迎图（图下面的文案会自动带上主菜单）")
        return

    if data == "a:set:ch":
        input_state.set_input(context, uid, "set_channel")
        await answer(q)
        await q.message.reply_text(
            "发播报频道的链接或 @用户名，比如 https://t.me/GGyonghu 或 @GGyonghu")
        return

    if data in ("a:set:mn", "a:set:mx"):
        which = "set_min" if data.endswith("mn") else "set_max"
        input_state.set_input(context, uid, which)
        await answer(q)
        await q.message.reply_text("发一个数字，比如 10" if which == "set_min" else "发一个数字，比如 100")
        return

    # ---------------- 播报目标 ----------------
    if data == "a:tg":
        await answer(q)
        await edit_text(q, tg_text(db), tg_kb(db))
        return
    if data.startswith("a:tg:p:"):
        page = int(data.split(":")[3])
        await answer(q)
        await edit_text(q, tg_text(db, page), tg_kb(db, page))
        return
    if data.startswith("a:tg:d:"):
        cid = data[7:]
        db.del_target(cid)
        db.audit(uid, "删除目标", cid)
        await answer(q, "已删除")
        await edit_text(q, tg_text(db), tg_kb(db))
        return
    if data.startswith("a:tg:t:"):
        cid = data[7:]
        v = db.toggle_target(cid)
        db.audit(uid, "切换目标", "%s %s" % (cid, "开" if v else "关"))
        await answer(q, "已开启" if v else "已关闭")
        await edit_text(q, tg_text(db), tg_kb(db))
        return
    if data in ("a:tg:ab", "a:tg:ar"):
        which = "add_target_b" if data.endswith("ab") else "add_target_r"
        input_state.set_input(context, uid, which)
        await answer(q)
        await q.message.reply_text("把目标群/频道里的一条消息转发给我；或直接发 @用户名 / -100xxxxxxxxxx")
        return

    # ---------------- 榜单 ----------------
    if data == "a:rk":
        await answer(q)
        await edit_text(q, rk_text(db), rk_kb(db))
        return
    if data == "a:rk:e":
        st = db.settings()
        enabled = not st["rank_enabled"]
        db.set_setting("rank_enabled", enabled)
        db.audit(uid, "切换榜单", "开" if enabled else "关")
        await answer(q, "已切换")
        await edit_text(q, rk_text(db), rk_kb(db))
        return
    if data == "a:rk:t":
        input_state.set_input(context, uid, "rk_time")
        await answer(q)
        await q.message.reply_text("发时间，比如 09:00,21:00")
        return

    # ---------------- 强制关注 ----------------
    if data == "a:fj":
        await answer(q)
        await edit_text(q, fj_text(db), fj_kb(db))
        return
    if data.startswith("a:fj:p:"):
        page = int(data.split(":")[3])
        await answer(q)
        await edit_text(q, fj_text(db, page), fj_kb(db, page))
        return
    if data == "a:fj:a":
        input_state.set_input(context, uid, "add_force_join")
        await answer(q)
        await q.message.reply_text(
            "转发频道里的一条消息给我，或直接发 @频道用户名 / -100xxxxxxxxxx\n"
            "添加前请先把机器人设为该频道管理员，否则无法检测关注状态。")
        return
    if data == "a:fj:t":
        await _check_force_join_channels(q, context, db)
        return
    if data == "a:fj:e":
        st = db.settings()
        enabled = not st["force_join_enabled"]
        db.set_setting("force_join_enabled", enabled)
        force_join.invalidate()
        db.audit(uid, "切换强制关注", "开" if enabled else "关")
        await answer(q, "已切换")
        await edit_text(q, fj_text(db), fj_kb(db))
        return
    if data.startswith("a:fj:d:"):
        cid = data[7:]
        db.del_force_join(cid)
        force_join.invalidate()
        db.audit(uid, "删除强制关注", cid)
        await answer(q, "已删除")
        await edit_text(q, fj_text(db), fj_kb(db))
        return

    # ---------------- 用户管理 ----------------
    if data == "a:user":
        await answer(q)
        await edit_text(q, user_list_text(db), user_list_kb(db))
        return
    if data.startswith("a:user:p:"):
        page = int(data.split(":")[3])
        await answer(q)
        await edit_text(q, user_list_text(db, page), user_list_kb(db, page))
        return
    if data == "a:us":
        input_state.set_input(context, uid, "user_search")
        await answer(q)
        await q.message.reply_text(
            "🔍 请输入用户 ID 或用户名关键词：",
            reply_markup=InlineKeyboardMarkup([[btn("❌ 取消", "a:user")]]))
        return
    if data.startswith("a:ud:"):
        target = int(data[5:])
        await answer(q)
        text_out, kb = user_detail(db, target)
        await edit_text(q, text_out, kb)
        return
    if data.startswith("a:uban:"):
        target = int(data[7:])
        row = db.get_user(target)
        if row is None:
            await answer(q, "用户不存在", alert=True)
            await edit_text(q, *user_detail(db, target))
            return
        if is_admin(target, db):
            await answer(q, "不能封禁管理员", alert=True)
            return
        blocked = not bool(row["blocked"])
        db.set_user_blocked(target, blocked)
        db.audit(uid, "封禁用户" if blocked else "解封用户",
                 "@%s %s" % (row["username"] or "-", target))
        await answer(q, "已封禁" if blocked else "已解封")
        await edit_text(q, *user_detail(db, target))
        return

    # ---------------- 管理员管理 ----------------
    if data == "a:adm":
        await answer(q)
        await edit_text(q, admins_text(db), admins_kb(db))
        return
    if data == "a:admadd":
        input_state.set_input(context, uid, "adm_add")
        await answer(q)
        await q.message.reply_text(
            "➕ 请输入新管理员的数字 Telegram ID：",
            reply_markup=InlineKeyboardMarkup([[btn("❌ 取消", "a:adm")]]))
        return
    if data.startswith("a:admdel:"):
        target = int(data[9:])
        admins = list(db.settings().get("admins") or [])
        if target == config.ADMIN_ID:
            await answer(q, "主管理员不可移除", alert=True)
        elif target not in admins:
            await answer(q, "不在管理员列表中", alert=True)
        else:
            db.set_setting("admins", [x for x in admins if x != target])
            db.audit(uid, "移除管理员", str(target))
            await answer(q, "已移除")
        await edit_text(q, admins_text(db), admins_kb(db))
        return

    # ---------------- 操作日志 ----------------
    if data == "a:logs":
        await answer(q)
        await edit_text(q, logs_text(db), logs_kb(db))
        return
    if data.startswith("a:logs:p:"):
        page = int(data.split(":")[3])
        await answer(q)
        await edit_text(q, logs_text(db, page), logs_kb(db, page))
        return

    # ---------------- 数据备份 ----------------
    if data == "a:backup":
        await _backup(q, context, db, uid)
        return

    await answer(q)


async def _check_force_join_channels(q, context, db) -> None:
    """检测机器人对各强制关注频道的成员状态，提前暴露权限问题。"""
    rows = db.force_join_list()
    await answer(q)
    if not rows:
        await edit_text(q, "<b>🤖 强制关注频道检测</b>\n\n还没有配置强制关注频道。",
                        InlineKeyboardMarkup([[btn("🔙 返回", "a:fj")]]))
        return
    bot = context.bot
    bot_id = getattr(bot, "id", None)
    if not bot_id:
        get_me = getattr(bot, "get_me", None)
        if callable(get_me):
            try:
                bot_id = (await get_me()).id
            except Exception:
                bot_id = None
    labels = {
        "creator": "✅ 机器人是频道创建者",
        "administrator": "✅ 机器人是管理员",
        "member": "⚠️ 机器人非管理员，无法可靠检测用户关注状态",
        "left": "❌ 机器人不在频道",
        "kicked": "❌ 机器人已被踢出频道",
    }
    lines = ["<b>🤖 强制关注频道检测</b>", ""]
    for r in rows[:20]:
        title = T.h((r["title"] or r["chat_id"])[:60])
        if not bot_id:
            result = "❌ 无法获取机器人 ID"
        else:
            try:
                member = await bot.get_chat_member(r["chat_id"], bot_id)
                status = getattr(member, "status", "")
                result = labels.get(status, "未知状态：%s" % T.h(status))
            except Exception as exc:
                result = "❌ 检测失败：%s" % T.h(type(exc).__name__)
        lines.append("📢 %s · <code>%s</code>\n　└ %s" % (title, T.h(r["chat_id"]), result))
    if len(rows) > 20:
        lines.append("……还有 %d 个频道未显示" % (len(rows) - 20))
    await edit_text(q, "\n".join(lines), InlineKeyboardMarkup([[btn("🔙 返回", "a:fj")]]))


async def _backup(q, context, db, uid: int) -> None:
    await answer(q, "正在备份…")
    try:
        path = backup.create(db)
    except Exception as exc:
        log.exception("backup failed")
        db.audit(uid, "数据备份失败", str(exc)[:160])
        await q.message.reply_text("❌ 备份失败：%s" % exc)
        return
    size = path.stat().st_size
    db.audit(uid, "数据备份", "%s (%s)" % (path.name, backup.human_size(size)))
    text_out = (
        "💾 <b>备份完成</b>\n\n"
        "文件：<code>%s</code>\n大小：<code>%s</code>\n目录：<code>%s</code>\n"
        "自动保留最近 %d 份 bot-*.db 快照。" % (
            T.h(path.name), backup.human_size(size), T.h(str(path.parent)), backup.KEEP))
    send_doc = getattr(context.bot, "send_document", None)
    sent = False
    if callable(send_doc) and size <= 45 * 1024 * 1024:
        try:
            with path.open("rb") as stream:
                await send_doc(chat_id=uid, document=stream, filename=path.name,
                               caption="💾 数据备份 %s" % path.name)
            sent = True
        except Exception:
            log.warning("backup upload failed; file kept at %s", path, exc_info=True)
    if not sent:
        if size > 45 * 1024 * 1024:
            text_out += "\n文件较大，未上传 Telegram，请到服务器目录查看。"
        elif callable(send_doc):
            text_out += "\n（文件上传失败，备份已保留在服务器目录）"
    await q.message.reply_text(text_out, parse_mode=ParseMode.HTML)


async def _do_manual_scan(context, q=None):
    db = context.bot_data["db"]
    scanner = context.bot_data["scanner"]
    try:
        before = db.conn.execute("SELECT COUNT(*) c FROM events WHERE sent=0").fetchone()["c"]
        await scanner.fast_scan()
        await scanner.enrich_new()
        scanner.tick_soon()
        context.bot_data["broadcaster"].wake()
        after = db.conn.execute("SELECT COUNT(*) c FROM events WHERE sent=0").fetchone()["c"]
        n = max(0, after - before)
        if q is not None:
            await q.message.reply_text(
                "🔍 扫描完成：新增 %d 条待播事件\n（库里共 %d 场在拍，排队按 30 条/分钟发）"
                % (n, db.conn.execute("SELECT COUNT(*) c FROM names WHERE status='On auction'").fetchone()["c"]))
    except Exception as e:
        log.exception("manual scan failed")
        if q is not None:
            try:
                await q.message.reply_text("扫描失败：%s" % e)
            except Exception:
                log.warning("failed to report manual scan error to admin")


async def _test_broadcast(context, uid: int):
    db = context.bot_data["db"]
    tg = db.targets("broadcast") or db.targets("rank")
    if not tg:
        await context.bot.send_message(uid, "还没有播报目标：先到 🎯 播报目标 里加一个")
        return
    # 造一条假事件
    st = db.settings()
    row = db.conn.execute(
        "SELECT * FROM names WHERE status='On auction' AND minbid BETWEEN ? AND ?"
        " ORDER BY minbid DESC LIMIT 1", (st["min_ton"], st["max_ton"])).fetchone()
    if row is None:
        row = db.conn.execute(
            "SELECT * FROM names WHERE status='On auction' ORDER BY minbid LIMIT 1").fetchone()
    name = row["name"] if row else "shuanxi"
    price = row["minbid"] if row else 25
    ev = {"name": name, "etype": "new_auction", "old_price": 0, "new_price": price,
          "extra": '{"buy": 0, "end": "", "is_word": 1}', "id": 0}
    for t in tg:
        await context.bot_data["broadcaster"].send_event(t["chat_id"], ev)
