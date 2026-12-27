# -*- coding: utf-8 -*-
"""Fragment 站内 API：有界并发、全局节流和限流熔断。"""
from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from typing import Any

import httpx

log = logging.getLogger(__name__)

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
HASH_RE = re.compile(r"hash=([a-z0-9]+)")
NAME_RE = re.compile(r"/username/([a-zA-Z0-9_]{1,64})\Z")
DEFAULT_STATUS = {"auction": "On auction", "sale": "For sale", "sold": "Sold", "": "Available"}
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}


class Blocked(Exception):
    """限流、网络故障或响应不可信；调用者应退避，不能按空结果更新状态。"""


def amount(value: Any) -> int | float:
    """保留展示用 TON 小数，拒绝无穷值、负值和非数字。"""
    try:
        number = Decimal(str(value).replace(",", "").replace("\xa0", "").strip())
    except (InvalidOperation, ValueError):
        raise ValueError("invalid TON amount") from None
    if not number.is_finite() or number < 0 or number > Decimal("1e18"):
        raise ValueError("invalid TON amount")
    return int(number) if number == number.to_integral_value() else float(number)


class _PageParser(HTMLParser):
    """用属性和标签边界解析；结果顺序、引号和属性顺序均不影响解析。"""
    def __init__(self, default_status: str):
        super().__init__(convert_charrefs=True)
        self.default_status = default_status
        self.rows: list[dict] = []
        self.row: dict | None = None
        self.stack: list[str] = []
        self.capture: tuple[str, int] | None = None
        self.buffers: dict[str, list[str]] = {}
        self.detail = {"status": "", "minbid": 0, "buy": 0, "end": ""}
        self.detail_capture: tuple[str, int] | None = None
        self.page_depth = 0
        self.detail_status: list[str] = []
        self._detail_status_seen = False

    def handle_starttag(self, tag: str, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag not in VOID_TAGS:
            self.page_depth += 1
        if tag == "time" and attrs.get("datetime") and not self.detail["end"]:
            self.detail["end"] = attrs["datetime"]
        for cls, key in (("js-place-bid-btn", "minbid"), ("js-buy-now-btn", "buy")):
            if cls in classes and attrs.get("data-bid-amount") is not None:
                self.detail[key] = amount(attrs["data-bid-amount"])
        if (not self._detail_status_seen and self.detail_capture is None
                and any(c in classes for c in ("tm-status-avail", "tm-status-unavail"))):
            self.detail_capture = ("status", self.page_depth)
        if tag == "tr":
            self.row = {"name": "", "status": self.default_status, "price": 0, "end": ""} if "tm-row-selectable" in classes else None
            self.stack = []
            self.capture = None
            self.buffers = {}
        if self.row is None:
            return
        if tag not in VOID_TAGS:
            self.stack.append(tag)
        if tag == "a":
            name = NAME_RE.fullmatch(attrs.get("href") or "")
            if name:
                self.row["name"] = name.group(1).lower()
        if tag == "time" and attrs.get("datetime"):
            when = attrs.get("datetime")
            if when:
                self.row["end"] = str(when)
        row_key: str | None = None
        if any(c in classes for c in ("tm-status-avail", "tm-status-unavail")):
            row_key = "status"
        elif "icon-ton" in classes and "price" not in self.buffers:
            row_key = "price"
        if row_key:
            self.buffers[row_key] = []
            self.capture = (row_key, len(self.stack))

    def handle_startendtag(self, tag: str, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID_TAGS:
            self.handle_endtag(tag)

    def handle_data(self, data: str):
        if self.row is not None and self.capture:
            self.buffers[self.capture[0]].append(data)
        if self.detail_capture:
            self.detail_status.append(data)

    def handle_endtag(self, tag: str):
        if self.detail_capture and self.detail_capture[1] >= self.page_depth:
            self.detail_capture = None
            self._detail_status_seen = True
        if self.page_depth:
            self.page_depth -= 1
        if self.row is None:
            return
        if tag == "tr":
            if self.row["name"]:
                if "price" in self.buffers:
                    self.row["price"] = amount("".join(self.buffers["price"]))
                elif self.row["status"] in ("On auction", "For sale", "Sold"):
                    raise ValueError("missing price in search row")
                if "status" in self.buffers:
                    self.row["status"] = " ".join("".join(self.buffers["status"]).split())
                self.rows.append(self.row)
            self.row = None
            self.capture = None
            self.stack = []
            return
        if tag in self.stack:
            depth = len(self.stack) - self.stack[::-1].index(tag)
            if self.capture and self.capture[1] >= depth:
                self.capture = None
            del self.stack[depth - 1:]


def parse_rows(html: str, default_status: str = "") -> list[dict]:
    parser = _PageParser(default_status)
    parser.feed(html)
    parser.close()
    if "/username/" in html and not parser.rows:
        raise ValueError("unrecognized username search markup")
    return parser.rows


_WALLET_RE = re.compile(
    r'<a[^>]*href="https://gram\.org/address/([A-Za-z0-9_-]{20,80})"[^>]*class="tm-wallet"[^>]*>(.*?)</a>', re.S)


def parse_wallets(html: str) -> dict:
    """从详情页的 Bid History / Ownership History 取第一个钱包地址（地址 + 显示名）。"""
    out: dict[str, dict] = {}
    for key, marker in (("bidder", "Bid History"), ("owner", "Ownership History")):
        pos = html.find(marker)
        if pos < 0:
            continue
        match = _WALLET_RE.search(html, pos)
        if not match:
            continue
        label = re.sub(r"<[^>]+>", "", match.group(2))
        label = " ".join(label.split())[:80]
        out[key] = {"addr": match.group(1), "name": label}
    return out


class Fragment:
    def __init__(self, concurrency: int = 16, request_interval: float = 0.1,
                 detail_interval: float = 0.6, cooldown: float = 120):
        if not 1 <= concurrency <= 64:
            raise ValueError("concurrency must be in 1..64")
        if min(request_interval, detail_interval, cooldown) < 0:
            raise ValueError("intervals must be nonnegative")
        self.concurrency = concurrency
        self.sem = asyncio.Semaphore(concurrency)
        self._detail_sem = asyncio.Semaphore(min(4, concurrency))
        self._rate_lock = asyncio.Lock()
        self._hash_lock = asyncio.Lock()
        self.request_interval = request_interval
        self.detail_interval = detail_interval
        self.cooldown = cooldown
        self._next_request_at = self._next_detail_at = self._blocked_until = 0.0
        self.client: httpx.AsyncClient | None = None
        self.hash = ""
        self.requests = 0
        self.blocked = False
        self._last_hash_at = 0.0

    def configure_concurrency(self, concurrency: int) -> None:
        """仅在 scanner 的独占操作边界调用，保证替换时没有在途请求。"""
        if not 1 <= concurrency <= 64:
            raise ValueError("concurrency must be in 1..64")
        if concurrency != self.concurrency:
            self.concurrency = concurrency
            self.sem = asyncio.Semaphore(concurrency)
            self._detail_sem = asyncio.Semaphore(min(4, concurrency))

    async def start(self) -> None:
        if self.client is None:
            self.client = httpx.AsyncClient(
                timeout=httpx.Timeout(25.0),
                headers={"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9",
                         "Referer": "https://fragment.com/", "Origin": "https://fragment.com"},
                follow_redirects=False,
            )
        await self.refresh_hash()

    async def close(self) -> None:
        if self.client is not None:
            await self.client.aclose()
            self.client = None
            self.hash = ""

    def _block(self, reason: str) -> Blocked:
        # 连续被挡时指数退避（120s 起，封顶 30 分钟）；成功请求后清零。
        self.blocked = True
        self._block_streak = getattr(self, "_block_streak", 0) + 1
        wait = min(self.cooldown * (2 ** (self._block_streak - 1)), 1800)
        self._blocked_until = max(self._blocked_until, time.monotonic() + wait)
        return Blocked(reason)

    async def _wait_turn(self, detail: bool = False) -> None:
        async with self._rate_lock:
            if time.monotonic() < self._blocked_until:
                raise Blocked("Fragment cooling down")
            deadline = max(self._next_request_at, self._next_detail_at if detail else 0)
            delay = deadline - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            if time.monotonic() < self._blocked_until:
                raise Blocked("Fragment cooling down")
            self._next_request_at = time.monotonic() + self.request_interval
            if detail:
                self._next_detail_at = time.monotonic() + self.detail_interval

    async def _request(self, method: str, url: str, *, detail: bool = False, **kwargs):
        if self.client is None:
            raise RuntimeError("Fragment client not started")
        async with self.sem:
            await self._wait_turn(detail)
            self.requests += 1
            response = await self.client.request(method, url, **kwargs)
        if response.status_code != 200:
            raise self._block("http %s" % response.status_code)
        self.blocked = False
        self._block_streak = 0
        return response

    async def refresh_hash(self, stale_hash: str | None = None) -> str:
        async with self._hash_lock:
            if stale_hash is not None and self.hash and self.hash != stale_hash:
                return self.hash
            try:
                r = await self._request("GET", "https://fragment.com/")
            except httpx.HTTPError as exc:
                raise self._block("homepage network error: %s" % type(exc).__name__) from exc
            match = HASH_RE.search(r.text or "")
            if not match:
                raise self._block("no hash in homepage")
            self.hash = match.group(1)
            self._last_hash_at = time.monotonic()
            return self.hash

    async def _post(self, fields: dict[str, Any]) -> dict:
        r = await self._request(
            "POST", "https://fragment.com/api?hash=%s" % self.hash,
            data=fields, headers={"X-Requested-With": "XMLHttpRequest"})
        try:
            result = r.json()
        except ValueError:
            raise self._block("non-json response") from None
        if not isinstance(result, dict):
            raise self._block("non-object response (possibly rate limited)")
        self._block_streak = 0
        return result

    async def search(self, query: str, filter_: str = "", sort: str = "") -> list[dict]:
        if self.client is None:
            await self.start()
        elif not self.hash:
            await self.refresh_hash()
        fields = {"method": "searchAuctions", "type": "usernames", "sort": sort,
                  "filter": filter_, "query": query}
        for attempt in range(2):
            old_hash = self.hash
            try:
                result = await self._post(fields)
                if result.get("ok") is True:
                    html = result.get("html") or result.get("body") or ""
                    if not isinstance(html, str):
                        raise self._block("search HTML must be a string")
                    try:
                        return parse_rows(html, DEFAULT_STATUS.get(filter_, ""))
                    except ValueError as exc:
                        raise self._block("invalid search row: %s" % exc) from exc
                if attempt == 0:
                    await self.refresh_hash(stale_hash=old_hash)
                    continue
                raise self._block("no ok after hash refresh")
            except httpx.HTTPError as exc:
                if attempt == 0:
                    await asyncio.sleep(1.0)
                    continue
                raise self._block("network error: %s" % type(exc).__name__) from exc
        raise self._block("search failed")

    async def detail(self, name: str) -> dict | None:
        if not NAME_RE.fullmatch("/username/" + name):
            raise ValueError("invalid username")
        if self.client is None:
            await self.start()
        try:
            async with self._detail_sem:
                response = await self._request("GET", "https://fragment.com/username/%s" % name, detail=True)
        except httpx.HTTPError as exc:
            raise self._block("detail network error: %s" % type(exc).__name__) from exc
        parser = _PageParser("")
        try:
            parser.feed(response.text)
            parser.close()
        except ValueError as exc:
            raise self._block("invalid detail amount") from exc
        parser.detail["status"] = " ".join("".join(parser.detail_status).split())
        try:
            parser.detail.update(parse_wallets(response.text))
        except Exception:  # 地址解析失败不影响价格/时间
            log.debug("wallet parse failed for %s", name)
        return parser.detail


async def jitter(a: float = 0.03, b: float = 0.12) -> None:
    await asyncio.sleep(random.uniform(a, b))
