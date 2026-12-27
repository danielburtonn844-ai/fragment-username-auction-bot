# -*- coding: utf-8 -*-
"""限速发送及持久化的按目标投递队列。"""
from __future__ import annotations

import asyncio
import datetime
import io
import json
import logging
import time
from typing import Any, Awaitable, Callable

from telegram.constants import ParseMode
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import Application

from . import poster, text as T

log = logging.getLogger(__name__)
GLOBAL_PER_MIN = 30
PER_CHAT_PER_MIN = 20
LINK = "https://fragment.com/username/%s"
BTN_ICON = {"🛒": "5222148368955877900"}


def kb(name: str, emoji_ids: dict | None = None, use_emoji: bool = True):
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    icon = (emoji_ids or {}).get("cart") or BTN_ICON.get("🛒") if use_emoji else None
    try:
        if icon:
            btn = InlineKeyboardButton("去 Fragment 看", url=LINK % name, icon_custom_emoji_id=icon)
        else:
            btn = InlineKeyboardButton("去 Fragment 看", url=LINK % name)
    except TypeError:
        btn = InlineKeyboardButton("🛒 去 Fragment 看", url=LINK % name)
    return InlineKeyboardMarkup([[btn]])


def _event_priority(ev) -> tuple:
    try:
        extra = json.loads(ev["extra"] or "{}")
        word = bool(extra.get("is_word")) if isinstance(extra, dict) else False
    except (TypeError, ValueError):
        word = False
    return (not word, -(ev["new_price"] or 0), ev["id"])


class Broadcaster:
    def __init__(self, app: Application, db):
        self.app = app
        self.bot = app.bot
        self.db = db
        self._global_times: list[float] = []
        self._chat_times: dict[str, list[float]] = {}
        self._forbidden_noticed: dict[str, float] = {}
        self._rate_lock = asyncio.Lock()
        self._retry_until = 0.0
        self._failure_delay: dict[tuple[int, str], float] = {}
        self.wakeup = asyncio.Event()
        self.enricher: Callable[[int], Awaitable[Any]] | None = None  # 发送前就地补详情

    def wake(self) -> None:
        self.wakeup.set()

    async def _rate_wait(self, chat_id: str) -> None:
        """共享限流锁保证榜单、手动测试及队列并发时仍遵守配额。"""
        chat_id = str(chat_id)
        async with self._rate_lock:
            while True:
                now = time.monotonic()
                self._global_times = [t for t in self._global_times if now - t < 60]
                self._chat_times = {cid: live for cid, times in self._chat_times.items()
                                    if (live := [t for t in times if now - t < 60])}
                ct = self._chat_times.get(chat_id, [])
                waits = [self._retry_until - now]
                if len(self._global_times) >= GLOBAL_PER_MIN:
                    waits.append(60 - (now - self._global_times[0]) + 0.05)
                if len(ct) >= PER_CHAT_PER_MIN:
                    waits.append(60 - (now - ct[0]) + 0.05)
                if self._global_times:
                    waits.append(60.0 / GLOBAL_PER_MIN - (now - self._global_times[-1]))
                wait = max(waits)
                if wait <= 0:
                    self._global_times.append(now)
                    self._chat_times.setdefault(chat_id, []).append(now)
                    return
                await asyncio.sleep(max(0.05, wait))

    def defer_retry(self, error: RetryAfter) -> float:
        duration = error.retry_after
        seconds = duration.total_seconds() if isinstance(duration, datetime.timedelta) else float(duration)
        delay = max(1, seconds) + 1
        self._retry_until = max(self._retry_until, time.monotonic() + delay)
        return delay

    def _log_failure(self, chat_id: str, ev, error: str, delay: float = 0) -> None:
        self.db.log_broadcast(chat_id, ev["id"], 0, 0, error)
        # 仅队列中的事件需要把特殊退避传给持久化投递记录。
        if delay:
            self._failure_delay[(ev["id"], chat_id)] = delay

    async def send_event(self, chat_id: str, ev) -> bool:
        chat_id = str(chat_id)
        self._failure_delay.pop((ev["id"], chat_id), None)
        st = self.db.settings()
        use_emoji = bool(st.get("use_custom_emoji", True))
        try:
            caption = T.apply_emoji(T.event_caption(ev, st.get("emoji_ids")), use_emoji)
        except Exception as e:
            log.exception("event caption failed event_id=%s", ev["id"])
            self._log_failure(chat_id, ev, "caption: %s" % e)
            return False
        try:
            img = await asyncio.to_thread(poster.render, ev["name"])
        except Exception:
            log.warning("poster failed for %s; sending text", ev["name"], exc_info=True)
            img = None
        for _attempt in range(3):
            # 每次 API 尝试都计入限额，包括重试和 emoji 降级。
            await self._rate_wait(chat_id)
            if self._soon_obsolete_reason(ev):
                return False  # 排队/限速期间已过期；队列负责原子归档。
            try:
                markup = kb(ev["name"], st.get("emoji_ids"), use_emoji)
                if img:
                    m = await self.bot.send_photo(
                        chat_id=chat_id, photo=io.BytesIO(img), caption=caption,
                        parse_mode=ParseMode.HTML, reply_markup=markup)
                else:
                    m = await self.bot.send_message(
                        chat_id=chat_id, text=caption, parse_mode=ParseMode.HTML,
                        reply_markup=markup)
                self.db.log_broadcast(chat_id, ev["id"], m.message_id if m else 0, 1)
                return True
            except RetryAfter as e:
                delay = self.defer_retry(e)
                self._log_failure(chat_id, ev, "retry_after: %s" % e, delay)
                return False
            except Forbidden as e:
                self._log_failure(chat_id, ev, "forbidden: %s" % e, 3600)
                await self._notice_forbidden(chat_id, ev["name"], str(e))
                return False
            except TelegramError as e:
                err = str(e)
                low = err.lower()
                if use_emoji and any(s in low for s in ("custom emoji", "custom_emoji", "tg-emoji", "emoji_id_invalid")):
                    self.db.set_setting("use_custom_emoji", False)
                    use_emoji = False
                    caption = T.strip_emoji(T.event_caption(ev, {}))
                    continue
                # 超时可能已送达，交给持久队列退避，而非立即重复发送。
                self._log_failure(chat_id, ev, err)
                return False
        self._log_failure(chat_id, ev, "send retries exhausted")
        return False

    async def _notice_forbidden(self, chat_id: str, name: str, error: str) -> None:
        from .config import ADMIN_ID
        now = time.time()
        if not ADMIN_ID or now - self._forbidden_noticed.get(chat_id, 0) <= 600:
            return
        self._forbidden_noticed[chat_id] = now
        try:
            await self._rate_wait(str(ADMIN_ID))
            await self.bot.send_message(
                ADMIN_ID, "⚠️ 机器人无法向 %s 发送 @%s\n原因：%s\n请检查目标及机器人发帖权限。" % (chat_id, name, error))
        except TelegramError:
            log.warning("failed to notify administrator about forbidden target %s", chat_id)

    def _soon_obsolete_reason(self, ev) -> str:
        if ev["etype"] != "soon":
            return ""
        current = self.db.get_name(ev["name"])
        if current is not None and current["status"] in ("Sold", "Available", "For sale"):
            return "auction status changed to %s" % current["status"]
        try:
            extra = json.loads(ev["extra"] or "{}")
        except (TypeError, ValueError):
            extra = {}
        if not isinstance(extra, dict):
            extra = {}
        current_end_text = current["end_at"] if current is not None else ""
        event_end = extra.get("end") or current_end_text
        try:
            end = datetime.datetime.fromisoformat(event_end.replace("Z", "+00:00"))
            if end.tzinfo is None:
                return ""
        except (AttributeError, TypeError, ValueError):
            return ""  # 时间未知不能据此丢弃提醒。
        if end <= datetime.datetime.now(datetime.timezone.utc):
            return "auction reminder deadline passed"
        try:
            current_end = datetime.datetime.fromisoformat(current_end_text.replace("Z", "+00:00"))
            if current_end.tzinfo is not None and current_end != end:
                return "auction deadline changed"
        except (AttributeError, TypeError, ValueError):
            pass
        return ""

    def _expire_soon(self, ev) -> bool:
        reason = self._soon_obsolete_reason(ev)
        if not reason:
            return False
        with self.db.transaction():
            cursor = self.db.conn.execute("UPDATE events SET sent=1 WHERE id=? AND sent=0", (ev["id"],))
            if cursor.rowcount:
                self.db.conn.execute(
                    "UPDATE event_deliveries SET state='expired',last_error=?,updated_at=? "
                    "WHERE event_id=? AND state='pending'", (reason, int(time.time()), ev["id"]))
                self.db.audit(0, "过期提醒", "event_id=%s name=%s reason=%s" % (ev["id"], ev["name"], reason))
        return True

    def _ensure_deliveries(self, event_id: int, targets: list[str]) -> None:
        # 首次投递时固定目标快照；新加频道不会收到历史事件。
        if self.db.conn.execute("SELECT 1 FROM event_deliveries WHERE event_id=? LIMIT 1", (event_id,)).fetchone():
            return
        for cid in targets:
            self.db.conn.execute(
                "INSERT OR IGNORE INTO event_deliveries(event_id,chat_id,updated_at) VALUES(?,?,?)",
                (event_id, cid, int(time.time())))
        self.db.commit()

    async def deliver_pending(self, limit: int = 120) -> bool:
        """执行一批就绪投递；返回是否有实际进展，供主循环决定等待。"""
        tl = self.db.targets("broadcast") or self.db.targets("rank")
        targets = [str(t["chat_id"]) for t in tl]
        if not targets:
            return False  # 保留事件，等待管理员添加/启用目标。
        placeholders = ",".join("?" for _ in targets)
        evs = self.db.conn.execute(
            "SELECT e.* FROM events e WHERE e.sent=0 AND ("
            "NOT EXISTS(SELECT 1 FROM event_deliveries d WHERE d.event_id=e.id) OR "
            "EXISTS(SELECT 1 FROM event_deliveries d WHERE d.event_id=e.id AND d.state='pending' "
            "AND d.next_attempt<=? AND d.chat_id IN (" + placeholders + ")) OR "
            "NOT EXISTS(SELECT 1 FROM event_deliveries d WHERE d.event_id=e.id AND d.state!='sent')) ORDER BY e.id LIMIT ?",
            (time.time(), *targets, limit)).fetchall()
        progressed = False
        for ev in sorted(evs, key=_event_priority):
            eid = ev["id"]
            if self.enricher and ev["etype"] in ("new_auction", "bid_up", "sold", "to_sale", "soon") \
                    and '"_enr"' not in (ev["extra"] or ""):
                try:
                    await self.enricher(eid)
                    ev = self.db.conn.execute("SELECT * FROM events WHERE id=?", (eid,)).fetchone()
                except Exception:
                    log.warning("pre-send enrich failed event_id=%s", eid, exc_info=True)
            if self._expire_soon(ev):
                progressed = True
                continue
            self._ensure_deliveries(eid, targets)
            deliveries = self.db.conn.execute(
                "SELECT * FROM event_deliveries WHERE event_id=? AND state='pending' AND next_attempt<=?",
                (eid, time.time())).fetchall()
            for delivery in deliveries:
                cid = delivery["chat_id"]
                if cid not in targets:
                    continue  # 禁用/删除的目标保留未完成记录，不阻塞其他事件。
                # 支持旧版 broadcast_log 迁移，也关闭成功日志写入后进程退出的窗口。
                previous = self.db.conn.execute(
                    "SELECT message_id FROM broadcast_log WHERE event_id=? AND chat_id=? AND ok=1 ORDER BY id DESC LIMIT 1",
                    (eid, cid)).fetchone()
                ok = previous is not None or await self.send_event(cid, ev)
                progressed = True
                if not ok and self._expire_soon(ev):
                    break
                if ok:
                    self.db.conn.execute(
                        "UPDATE event_deliveries SET state='sent',attempts=attempts+1,next_attempt=0,"
                        "message_id=COALESCE((SELECT message_id FROM broadcast_log WHERE event_id=? AND chat_id=? "
                        "AND ok=1 ORDER BY id DESC LIMIT 1),0),last_error='',updated_at=? WHERE event_id=? AND chat_id=?",
                        (eid, cid, int(time.time()), eid, cid))
                else:
                    attempts = delivery["attempts"] + 1
                    delay = self._failure_delay.pop((eid, cid), 0) or min(3600, 30 * 2 ** min(attempts - 1, 7))
                    self.db.conn.execute(
                        "UPDATE event_deliveries SET attempts=?,next_attempt=?,last_error=COALESCE("
                        "(SELECT err FROM broadcast_log WHERE event_id=? AND chat_id=? AND ok=0 ORDER BY id DESC LIMIT 1),''),"
                        "updated_at=? WHERE event_id=? AND chat_id=?",
                        (attempts, time.time() + delay, eid, cid, int(time.time()), eid, cid))
                self.db.commit()
            if not self.db.conn.execute(
                "SELECT 1 FROM event_deliveries WHERE event_id=? AND state!='sent' LIMIT 1", (eid,)).fetchone():
                self.db.mark_event_sent(eid)
                self.db.commit()
        return progressed

    async def loop(self) -> None:
        while True:
            try:
                # 清除在读取队列之前，避免检查为空之后清除刚到的唤醒信号。
                self.wakeup.clear()
                progressed = await self.deliver_pending()
                if not progressed:
                    try:
                        await asyncio.wait_for(self.wakeup.wait(), timeout=10)
                    except asyncio.TimeoutError:
                        pass
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("broadcast queue iteration failed")
                await asyncio.sleep(3)
