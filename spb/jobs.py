# -*- coding: utf-8 -*-
"""后台任务：扫描 / 预加载 / 补漏 / 榜单 / 心跳。"""
from __future__ import annotations

import asyncio
import datetime
import io
import logging
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode
from telegram.error import RetryAfter, TelegramError

from . import poster
from .fragment import Blocked
from .panels import adm_home_text, item_caption, q_ranks
from .pinyin import subset57

log = logging.getLogger(__name__)
TZ = datetime.timezone(datetime.timedelta(hours=8))
RANK_TITLE = [("r1", "💰 拍卖最低出价榜"), ("r2", "⭐ 真词拍卖榜")]


def _today_str() -> str:
    return datetime.datetime.now(TZ).strftime("%m-%d")


def _next_after(hh: int, mm: int, now: datetime.datetime | None = None) -> float:
    now = now or datetime.datetime.now(TZ)
    target = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if target <= now:
        target += datetime.timedelta(days=1)
    return (target - now).total_seconds()


def _parse_times(values) -> tuple[tuple[int, int], ...]:
    out = set()
    for value in values:
        try:
            hh, mm = [int(x) for x in value.split(":")]
            if 0 <= hh < 24 and 0 <= mm < 60:
                out.add((hh, mm))
        except (AttributeError, TypeError, ValueError):
            continue
    return tuple(sorted(out))


class Jobs:
    def __init__(self, app, db, scanner, broadcaster):
        self.app = app
        self.db = db
        self.scanner = scanner
        self.broadcaster = broadcaster
        self.bot = app.bot

    async def _wait_for_slot(self, get_times) -> datetime.datetime:
        """轮询配置和墙钟；保留目标时刻以免刚过触发点时误跳到明天。"""
        signature = None
        target = None
        while True:
            now = datetime.datetime.now(TZ)
            times = _parse_times(get_times())
            if times != signature:
                signature = times
                target = (now + datetime.timedelta(seconds=min(_next_after(hh, mm, now) for hh, mm in times))) if times else None
            if target is not None:
                left = (target - now).total_seconds()
                if left <= 0:
                    return target
                await asyncio.sleep(min(30, left))
            else:
                await asyncio.sleep(30)

    async def scan_loop(self):
        first = True
        # 失败重试期间预加载可能写入 names，不能因此把初始历史当新事件。
        initial_seed = self.db.conn.execute("SELECT COUNT(*) c FROM names").fetchone()["c"] == 0
        while True:
            try:
                await self.scanner.fast_scan(seed=first and initial_seed)
                first = False
                await self.scanner.enrich_new()
                self.scanner.tick_soon()
                self.broadcaster.wake()
            except Blocked as e:
                # fast_scan 是 fail_count 的唯一写入方。
                failures = max(1, self.scanner.fail_count)
                self.scanner.state["last_error"] = str(e)
                if failures == 3:
                    try:
                        from .config import ADMIN_ID
                        if ADMIN_ID:
                            await self._send(self.bot.send_message, ADMIN_ID, "⚠️ 扫描被限流，已自动降速等待：%s" % e)
                    except TelegramError:
                        log.warning("failed to notify administrator about scan limits")
                await asyncio.sleep(min(1800, 120 * 2 ** min(failures - 1, 4)))
                continue
            except Exception as e:
                log.exception("scan iteration failed")
                self.scanner.state["last_error"] = str(e)
                await asyncio.sleep(30)
                continue
            # 实时监听：一轮扫完歇 live_gap 秒就接着扫；关闭实时才按 scan_interval 分钟等。
            st = self.db.settings()
            if st.get("live_mode", True):
                gap = max(3, int(st.get("live_gap") or 20))
                deadline = time.monotonic() + gap
            else:
                interval = max(1, int(st["scan_interval"]))
                deadline = time.monotonic() + interval * 60
            while time.monotonic() < deadline:
                await asyncio.sleep(min(5, max(0.05, deadline - time.monotonic())))
                # 后台改了间隔/模式，最多 5 秒就生效
                st2 = self.db.settings()
                if st2.get("live_mode", True) != st.get("live_mode", True):
                    deadline = time.monotonic()
                    break

    async def reminder_loop(self):
        """截止提醒独立轮询，避免30分钟快扫周期跳过10分钟提醒档。"""
        while True:
            try:
                if self.scanner.tick_soon():
                    self.broadcaster.wake()
            except Exception:
                log.exception("auction reminder iteration failed")
            await asyncio.sleep(30)

    async def preload_loop(self):
        log.info("preload_loop started")
        while True:
            try:
                st = self.db.settings()
                ps = self.scanner._pstate()
                if ps["seeded"] == 0 and st.get("preload_enabled", True):
                    await self.scanner.preload_step(150)
                    self.scanner.state["last_error"] = ""
                    self.broadcaster.wake()
                    # 实时监听开启时让路给快扫，预加载每步多歇一会
                    await asyncio.sleep(45 if st.get("live_mode", True) else 1)
                else:
                    await asyncio.sleep(20)
            except Blocked as e:
                log.warning("preload blocked: %s", e)
                self.scanner.state["last_error"] = "预加载限流：%s" % e
                await asyncio.sleep(180)
            except Exception:
                log.exception("preload iteration failed")
                await asyncio.sleep(10)

    async def backfill_loop(self):
        while True:
            await self._wait_for_slot(lambda: ["03:00"])
            try:
                await self.backfill_once()
            except Blocked:
                log.warning("daily backfill blocked")
                await asyncio.sleep(300)
            except Exception:
                log.exception("daily backfill failed")
                await asyncio.sleep(60)

    async def backfill_once(self):
        st = self.db.settings()
        ps = self.scanner._pstate()
        if not st.get("backfill_enabled", True) or ps["seeded"] == 0:
            return
        sub = len(subset57())
        if not sub:
            raise ValueError("backfill asset is empty")
        if ps["idx"] == sub:
            # 兼容旧版本完成位置停在 len(sub) 的游标。
            await self.scanner.preload_step(1)
            ps = self.scanner._pstate()
        days = max(1, int(st.get("backfill_days") or 3))
        start, initial_round = ps["idx"], ps["round"]
        end = min(sub, start + (sub + days - 1) // days)
        while True:
            ps = self.scanner._pstate()
            if (ps["round"] != initial_round or ps["idx"] >= end or ps["idx"] < start
                    or not self.db.settings().get("backfill_enabled", True)):
                break
            result = await self.scanner.preload_step(min(150, end - ps["idx"]))
            self.broadcaster.wake()
            if result.get("done"):
                break  # start=0 整轮完成后 idx=0，不能只比较游标大小。

    async def rank_loop(self):
        while True:
            await self._wait_for_slot(lambda: self.db.settings().get("rank_times") or ["09:00", "21:00"])
            if not self.db.settings().get("rank_enabled", True):
                continue
            try:
                await self.send_ranks()
            except Exception:
                log.exception("scheduled ranks failed")
                await asyncio.sleep(30)

    async def _send(self, method, chat_id, *args, **kwargs):
        """榜单、心跳及告警和事件队列共用限流及 429 冷却。"""
        for attempt in range(3):
            await self.broadcaster._rate_wait(str(chat_id))
            try:
                return await method(chat_id, *args, **kwargs)
            except RetryAfter as e:
                self.broadcaster.defer_retry(e)
                if attempt == 2:
                    raise

    async def send_ranks(self):
        targets = self.db.targets("rank") or self.db.targets("broadcast")
        if not targets:
            return
        r1, r2 = q_ranks(self.db)
        data = {"r1": r1, "r2": r2}
        header = "🏆 <b>今日榜单</b> · %s" % _today_str()
        for target in targets:
            cid = target["chat_id"]
            try:
                message = await self._send(self.bot.send_message, cid, header, parse_mode=ParseMode.HTML)
                try:
                    await self._send(self.bot.pin_chat_message, cid, message.message_id, disable_notification=True)
                except TelegramError:
                    log.warning("cannot pin rank header in %s", cid)
            except TelegramError:
                log.warning("cannot send ranks to %s", cid, exc_info=True)
                continue
            for key, title in RANK_TITLE:
                rows = data[key]
                if not rows:
                    continue
                try:
                    await self._send(self.bot.send_message, cid, "%s · TOP %d" % (title, len(rows)), parse_mode=ParseMode.HTML)
                except TelegramError:
                    log.warning("cannot send rank title in %s", cid)
                    continue
                for i, row in enumerate(rows):
                    caption = item_caption(row) + "\n🏅 第 %d 名" % (i + 1)
                    try:
                        image = await asyncio.to_thread(poster.render, row["name"])
                    except Exception:
                        log.warning("rank poster failed for %s; sending text", row["name"], exc_info=True)
                        image = None
                    try:
                        if image:
                            await self._send(self.bot.send_photo, cid, io.BytesIO(image), caption=caption,
                                             parse_mode=ParseMode.HTML, reply_markup=self._item_kb(row["name"]))
                        else:
                            await self._send(self.bot.send_message, cid, caption,
                                             parse_mode=ParseMode.HTML, reply_markup=self._item_kb(row["name"]))
                    except TelegramError:
                        log.warning("rank item failed target=%s name=%s", cid, row["name"], exc_info=True)

    @staticmethod
    def _item_kb(name: str):
        return InlineKeyboardMarkup([[InlineKeyboardButton("🛒 去 Fragment 看", url="https://fragment.com/username/%s" % name)]])

    async def heartbeat_loop(self):
        while True:
            await self._wait_for_slot(lambda: ["09:00"])
            from .config import ADMIN_ID
            targets = [ADMIN_ID] if ADMIN_ID else []
            targets += [a for a in (self.db.settings().get("admins") or []) if a and a not in targets]
            text = "🫀 <b>每日状态</b>\n\n" + adm_home_text(self.db, self.scanner)
            delivered = 0
            for admin in targets:
                try:
                    await self._send(self.bot.send_message, admin, text, parse_mode=ParseMode.HTML)
                    delivered += 1
                except TelegramError as exc:
                    log.warning("daily heartbeat to %s failed: %s", admin, exc)
            if targets and not delivered:
                log.warning("daily heartbeat failed for every admin (%s)", targets)

    async def run(self):
        log.info("jobs.run start")
        tasks = [asyncio.create_task(loop(), name="spb." + loop.__name__) for loop in (
            self.scan_loop, self.preload_loop, self.backfill_loop, self.rank_loop, self.heartbeat_loop, self.reminder_loop)]
        try:
            # 任何循环意外退出都传播给入口；禁止悄悄失去一个后台功能。
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
            raise RuntimeError("background job exited unexpectedly")
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
