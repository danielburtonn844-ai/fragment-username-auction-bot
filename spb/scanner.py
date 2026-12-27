# -*- coding: utf-8 -*-
"""扫描器：快扫（411 音节 + 已知拍卖核价）、预加载/补漏（57% 子集枚举）、快结束提醒。"""
from __future__ import annotations

import asyncio
import datetime
import json
import time
from typing import Any
from functools import wraps

from .fragment import Blocked, Fragment, amount
from .pinyin import SYL, is_word, py_text, split2, subset57, word_text

MARK_SECONDS = {"3h": 3 * 3600, "2h": 2 * 3600, "30m": 30 * 60, "10m": 10 * 60}
MARK_LABEL = {"3h": "3 小时", "2h": "2 小时", "30m": "30 分钟", "10m": "10 分钟"}


def exclusive(method):
    """避免自动/手动扫描与预加载交叉写入、状态互相覆盖。"""
    @wraps(method)
    async def wrapped(self, *args, **kwargs):
        async with self._lock:
            configure = getattr(self.frag, "configure_concurrency", None)
            if configure:
                configure(int(self.db.settings()["preload_concurrency"]))
            return await method(self, *args, **kwargs)
    return wrapped


class Scanner:
    def __init__(self, db, frag: Fragment):
        self.db = db
        self.frag = frag
        self.state: dict[str, Any] = {"running": False, "kind": "", "done": 0, "total": 0, "started": 0.0, "last_error": ""}
        self.last_scan_ts = 0
        self.last_scan_ms = 0
        self.fail_count = 0
        self._lock = asyncio.Lock()
        self._known_rotation = 0

    # ---------- helpers ----------
    def in_range(self, v: int) -> bool:
        st = self.db.settings()
        return st["min_ton"] <= (v or 0) <= st["max_ton"]

    # ---------- apply rows → events ----------
    def apply_rows(self, rows: dict, seed: bool = False) -> int:
        with self.db.transaction():
            return self._apply_rows(rows, seed)

    def _load_existing(self, names) -> dict:
        """按批预取已有记录，避免逐行 SELECT 把快扫事务拖成 O(N) 次查询。"""
        keys = list(dict.fromkeys(name.lower() for name in names))
        found: dict = {}
        for start in range(0, len(keys), 400):
            chunk = keys[start:start + 400]
            marks = ",".join("?" for _ in chunk)
            for row in self.db.conn.execute(
                    "SELECT name,status,minbid,buy,end_at FROM names WHERE name IN (" + marks + ")", chunk):
                found[row["name"]] = row
        return found

    def _apply_rows(self, rows: dict, seed: bool = False) -> int:
        db = self.db
        st = db.settings()
        min_ton, max_ton = st["min_ton"], st["max_ton"]
        evs = 0
        existing = self._load_existing(rows)
        for name, row in rows.items():
            name = name.lower()
            status = row.get("status", "")
            # 缺失搜索结果不是拍卖结束的证据；仅应用明确识别的状态。
            if not split2(name) or status not in ("On auction", "For sale", "Available", "Sold"):
                continue
            cur = existing.get(name)
            old_status = cur["status"] if cur else ""
            old_min = cur["minbid"] if cur else 0
            old_buy = cur["buy"] if cur else 0
            old_end = cur["end_at"] if cur else ""
            price = amount(row.get("price", 0) or 0)
            end = row.get("end") or (old_end if old_status == status == "On auction" else "")
            w = 1 if is_word(name) else 0

            if status == "On auction":
                # 列表不带 buy 时保留同一场拍卖的详情补充值；明确 buy=0 时清除。
                buy = amount(row["buy"] or 0) if "buy" in row else (old_buy if old_status == status else 0)
                minbid = price
            elif status == "For sale":
                minbid, buy = 0, price
            elif status == "Available":
                minbid, buy = price, 0
            else:  # Sold / ''
                minbid, buy = 0, 0

            if old_status != status or (status == "On auction" and end != old_end):
                db.conn.execute("DELETE FROM soon_sent WHERE name=?", (name,))

            if cur is None:
                db.upsert_name(name, status, minbid, buy, end, w, py_text(name), word_text(name), cur=None)
                db.add_history(name, status, minbid, buy)
            else:
                changed = (status != old_status) or (minbid != old_min) or (buy != old_buy) or (end != old_end)
                db.upsert_name(name, status, minbid, buy, end, w, py_text(name), word_text(name), cur=cur)
                if changed:
                    db.add_history(name, status, minbid, buy)
            # 同一批里出现仅大小写不同的重复键时，后续行要看到本次写入后的值。
            existing[name] = {"status": status, "minbid": minbid, "buy": buy, "end_at": end}

            # 首轮只抑制新记录；已被快扫追踪的拍卖仍需产生差异事件。
            if seed and cur is None:
                continue

            if status == "On auction":
                if old_status != "On auction":
                    if min_ton <= price <= max_ton:
                        if db.add_event(name, "new_auction", 0, price,
                                        {"buy": buy, "end": end, "is_word": w}):
                            evs += 1
                else:
                    if price > old_min and min_ton <= price <= max_ton:
                        if db.add_event(name, "bid_up", old_min, price,
                                        {"buy": buy, "end": end, "is_word": w}):
                            evs += 1
                    if buy > 0 and old_buy == 0 and min_ton <= price <= max_ton:
                        if db.add_event(name, "buy_added", price, buy, {"end": end}):
                            evs += 1
            elif status == "Sold":
                if old_status == "On auction" and min_ton <= old_min <= max_ton:
                    if db.add_event(name, "sold", old_min, price, {}):
                        evs += 1
            elif status == "For sale":
                if old_status == "On auction" and min_ton <= old_min <= max_ton:
                    if db.add_event(name, "to_sale", old_min, price, {}):
                        evs += 1
            elif status in ("", "Available"):
                if old_status == "On auction" and min_ton <= old_min <= max_ton:
                    if db.add_event(name, "ended", old_min, 0, {}):
                        evs += 1
        db.commit()
        return evs

    # ---------- 快扫 ----------
    async def _search(self, query: str, filter_: str = "", sort: str = "") -> list:
        # 任何异常都交给上层处理，不能把失败当作搜索无结果。
        return await self.frag.search(query, filter_=filter_, sort=sort)

    async def _search_many(self, names, filter_: str, sort: str = "", concurrency: int | None = None):
        """固定数量 worker；首个错误取消其余请求，避免限流后继续打满队列。"""
        names = list(names)
        if not names:
            return []
        results = [None] * len(names)
        pending = iter(enumerate(names))

        async def worker():
            for index, name in pending:
                results[index] = await self._search(name, filter_, sort)
                self.state["done"] += 1

        raw_size = concurrency or getattr(self.frag, "concurrency", 16) or 16
        size = max(1, min(64, int(raw_size)))
        workers = [asyncio.create_task(worker()) for _ in range(min(size, len(names)))]
        try:
            await asyncio.gather(*workers)
        finally:
            for task in workers:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
        return results

    @exclusive
    async def fast_scan(self, seed: bool = False) -> int:
        """先完成可信搜索再原子更新；无精确结果的已知拍卖保留上次状态。"""
        t0 = time.monotonic()
        self.state.update(running=True, kind="fast", started=time.time(), done=0, total=0, last_error="")
        requests = 0
        try:
            all_syls = sorted(SYL)
            # 411 个前缀分 3 片轮转：每轮只扫 1/3，3 轮覆盖全部，轮次快 3 倍。
            if len(all_syls) > 150:
                self._syl_rotation = (getattr(self, "_syl_rotation", 0) + 1) % 2
                syls = all_syls[self._syl_rotation::2]
            else:
                syls = all_syls
            st0 = self.db.settings()
            # 区间内的拍卖每轮核价；另外把已过期但还挂着 On auction 的旧记录也复核，
            # 否则它们会永远停在 On auction（区间外，不在核价名单里）。
            known = [r["name"] for r in self.db.conn.execute(
                "SELECT name FROM names WHERE status='On auction' AND ("
                " (minbid BETWEEN ? AND ?) OR (end_at != '' AND end_at < ?))",
                (st0["min_ton"], st0["max_ton"],
                 datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")))]
            # 已知拍卖多时分两半，每轮只核一半（两轮全量），省一半请求、加快轮转。
            if len(known) > 40:
                self._known_rotation = (getattr(self, "_known_rotation", 0) + 1) % 3
                known = known[self._known_rotation::3]
            self.state["total"] = len(syls) + len(known)
            requests += len(syls)
            gathered = await self._search_many(syls, "auction", "listed")
            rows: dict[str, dict] = {}
            for result in gathered:
                for row in result:
                    name = row["name"].lower()
                    if split2(name):
                        # 同一轮重复前缀结果优先保留更高出价，避免并发快照倒退。
                        previous = rows.get(name)
                        if previous is None or amount(row.get("price", 0)) >= amount(previous.get("price", 0)):
                            rows[name] = row

            unresolved = known
            for filter_ in ("auction", "sold", "sale", ""):
                if not unresolved:
                    break
                if filter_ != "auction":
                    self.state["total"] += len(unresolved)
                requests += len(unresolved)
                results = await self._search_many(unresolved, filter_)
                missing = []
                for name, result in zip(unresolved, results, strict=True):
                    match = next((r for r in result if r["name"].lower() == name), None)
                    if match:
                        rows[name] = match
                    else:
                        missing.append(name)
                unresolved = missing
            # 缺席四种搜索仍不能证明结束；远端索引不一致时不清空本地记录。
            evs = self.apply_rows(rows, seed=seed)
            ms = int((time.monotonic() - t0) * 1000)
            self.last_scan_ts = int(time.time())
            self.last_scan_ms = ms
            self.db.add_scan("fast", ms, requests, len(rows), evs)
            self.fail_count = 0
            return evs
        except Exception as exc:
            if isinstance(exc, Blocked):
                self.fail_count += 1
            self.state["last_error"] = "%s: %s" % (type(exc).__name__, exc)
            self.db.add_scan("fast", int((time.monotonic() - t0) * 1000), requests, 0, 0,
                             self.state["last_error"])
            raise
        finally:
            self.state["running"] = False

    # ---------- 枚举（预加载 / 补漏） ----------
    def _pstate(self) -> dict:
        d = {}
        for r in self.db.conn.execute("SELECT k, v FROM preload_state"):
            d[r["k"]] = r["v"]
        try:
            state = {key: int(d.get(key, 0)) for key in ("idx", "round", "seeded")}
        except (TypeError, ValueError) as exc:
            raise ValueError("preload state must contain integer idx/round/seeded") from exc
        if state["idx"] < 0 or state["round"] < 0 or state["seeded"] not in (0, 1):
            raise ValueError("invalid preload state bounds")
        return state

    def _set_pstate(self, **kw) -> None:
        for k, v in kw.items():
            self.db.conn.execute(
                "INSERT INTO preload_state(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (k, str(v)))
        self.db.commit()

    async def enumerate_chunk(self, names: list[str], concurrency: int = 16) -> dict:
        """精确命中；任一请求失败则不前移游标，下一次安全重试这一批。"""
        results = await self._search_many(names, "auction", concurrency=concurrency)
        out = {}
        for name, result in zip(names, results, strict=True):
            match = next((row for row in result if row["name"].lower() == name), None)
            if match:
                out[name] = match
        return out

    @exclusive
    async def preload_step(self, chunk: int = 1500) -> dict:
        """跑一块枚举；返回状态。首轮（seeded=0）不产生事件。"""
        if chunk < 1:
            raise ValueError("chunk must be positive")
        sub = subset57()
        if not sub:
            raise ValueError("subset57 asset is empty or missing")
        ps = self._pstate()
        idx, rnd, seeded = ps["idx"], ps["round"], ps["seeded"]
        if idx == len(sub):
            # 兼容旧版本把完成位置写成 len(sub) 的状态。
            self._set_pstate(idx=0, round=rnd + 1, seeded=1)
            return {"done": True, "idx": 0, "total": len(sub), "events": 0}
        if idx < 0 or idx > len(sub):
            raise ValueError("preload index outside asset bounds")

        part = sub[idx: idx + chunk]
        self.state.update(running=True, kind="preload", started=time.time(),
                          done=idx, total=len(sub), last_error="")
        try:
            rows = await self.enumerate_chunk(part, concurrency=int(self.db.settings()["preload_concurrency"]))
            complete = idx + len(part) >= len(sub)
            with self.db.transaction():
                evs = self.apply_rows(rows, seed=(seeded == 0))
                self._set_pstate(idx=0 if complete else idx + len(part),
                                 seeded=1 if complete else seeded, round=rnd + int(complete))
            self.state["done"] = idx + len(part)
            return {"done": complete, "idx": 0 if complete else idx + len(part),
                    "total": len(sub), "events": evs}
        finally:
            self.state["running"] = False

    async def enrich_event(self, event_id: int) -> bool:
        """在发送前就地补详情（不占扫描锁）：一口价 + 上拍人/跟价人/买家地址。"""
        r = self.db.conn.execute(
            "SELECT id, name, etype, extra FROM events WHERE id=?", (event_id,)).fetchone()
        if r is None or r["etype"] not in ("new_auction", "bid_up", "sold", "to_sale", "soon"):
            return False
        try:
            d = await self.frag.detail(r["name"])
        except Exception:
            return False
        if d is None:
            return False
        try:
            ex = json.loads(r["extra"] or "{}")
            if not isinstance(ex, dict):
                ex = {}
        except (ValueError, TypeError):
            ex = {}
        etype = r["etype"]
        current = self.db.get_name(r["name"])
        status_ok = etype in ("sold", "to_sale") or (
            current is not None and d.get("status") == current["status"])
        if status_ok and etype == "new_auction" and d.get("buy"):
            ex["buy"] = amount(d["buy"])
        if d.get("owner") and etype in ("new_auction", "to_sale", "soon"):
            ex["owner"] = d["owner"]
        if d.get("bidder") and etype == "bid_up":
            ex["bidder"] = d["bidder"]
        if d.get("owner") and etype == "sold":
            ex["buyer"] = d["owner"]
        ex["_enr"] = 1
        with self.db.transaction():
            self.db.conn.execute("UPDATE events SET extra=? WHERE id=? AND sent=0",
                                 (json.dumps(ex, ensure_ascii=False), r["id"]))
            if etype == "new_auction" and ex.get("buy"):
                self.db.conn.execute("UPDATE names SET buy=? WHERE name=?", (ex["buy"], r["name"]))
        return True

    @exclusive
    async def enrich_new(self, limit: int = 40) -> None:
        """兜底：给还没补过的待发事件补详情（发送前由 Broadcaster 再补一次）。"""
        rows = self.db.conn.execute(
            "SELECT id FROM events WHERE sent=0 AND etype IN"
            " ('new_auction','bid_up','sold','to_sale') AND extra NOT LIKE '%\"_enr\"%' LIMIT ?",
            (limit,)).fetchall()
        for r in rows:
            await self.enrich_event(r["id"])

    def enqueue_bulk(self) -> int:
        """把库里当前在售（区间内）的拍卖全部排进播报队列。"""
        with self.db.transaction():
            return self._enqueue_bulk()

    def _enqueue_bulk(self) -> int:
        st = self.db.settings()
        lo, hi = int(st["min_ton"]), int(st["max_ton"])
        run = int(time.time())
        n = 0
        rows = self.db.conn.execute(
            "SELECT name,minbid,buy,end_at,is_word FROM names WHERE status='On auction'").fetchall()
        for r in rows:
            price = r["minbid"] or 0
            if not (lo <= price <= hi):
                continue
            extra = {"buy": r["buy"] or 0, "end": r["end_at"] or "",
                     "is_word": r["is_word"] or 0, "bulk": run}
            fp = "%s|bulk|%d" % (r["name"], run)
            cur = self.db.conn.execute(
                "INSERT OR IGNORE INTO events(ts,name,etype,old_price,new_price,extra,fp,sent)"
                " VALUES(?,?,?,?,?,?,?,0)",
                (run, r["name"], "new_auction", 0, price,
                 json.dumps(extra, ensure_ascii=False), fp))
            n += max(cur.rowcount, 0)
        self.db.commit()
        return n

    # ---------- 快结束提醒 ----------
    def tick_soon(self) -> int:
        with self.db.transaction():
            return self._tick_soon()

    def _tick_soon(self) -> int:
        st = self.db.settings()
        if not st["events"].get("soon", True):
            return 0
        marks = [m for m in st.get("soon_marks") or [] if m in MARK_SECONDS]
        if not marks:
            return 0
        ordered_marks = sorted(marks, key=lambda x: MARK_SECONDS[x])
        min_ton, max_ton = st["min_ton"], st["max_ton"]
        rows = self.db.conn.execute(
            "SELECT name, minbid, end_at FROM names WHERE status='On auction' AND end_at != ''"
        ).fetchall()
        sent = {(r["name"], r["mark"]) for r in self.db.conn.execute("SELECT name, mark FROM soon_sent")}
        n = 0
        nowu = datetime.datetime.now(datetime.timezone.utc)
        for r in rows:
            if not (min_ton <= (r["minbid"] or 0) <= max_ton):
                continue
            try:
                end = datetime.datetime.fromisoformat(r["end_at"].replace("Z", "+00:00"))
            except Exception:
                continue
            if end.tzinfo is None:
                # 远端未提供时区，不能靠服务器本地时区猜测截止时间。
                continue
            left = (end - nowu).total_seconds()
            if left <= 0:
                continue
            # 取最小命中的 mark
            hit = None
            for m in ordered_marks:
                if left <= MARK_SECONDS[m]:
                    hit = m
                    break
            if not hit or (r["name"], hit) in sent:
                continue
            if self.db.add_event(r["name"], "soon", r["minbid"], r["minbid"],
                                 {"mark": MARK_LABEL.get(hit, hit), "mark_key": hit + "|" + r["end_at"], "end": r["end_at"]}):
                n += 1
            self.db.conn.execute("INSERT OR IGNORE INTO soon_sent(name, mark) VALUES(?,?)", (r["name"], hit))
        self.db.commit()
        return n
