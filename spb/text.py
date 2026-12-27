# -*- coding: utf-8 -*-
"""文案：HTML 转义、会员表情、播报 caption。"""
from __future__ import annotations

import datetime
import html
import json
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from . import pinyin

TZ = datetime.timezone(datetime.timedelta(hours=8))
_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")


def h(s) -> str:
    return html.escape(str(s), quote=False)


def plain(text: str) -> str:
    """去掉 HTML 标签并反转义，作为解析失败时的纯文本兜底。"""
    return html.unescape(_TAG_RE.sub("", text or ""))


def em(tag: str, fallback: str, emoji_ids: dict) -> str:
    """会员表情：有 id 用 tg-emoji，没有就普通 emoji。"""
    eid = (emoji_ids or {}).get(tag)
    if eid and re.fullmatch(r"[0-9]{1,32}", str(eid)):
        return '<tg-emoji emoji-id="%s">%s</tg-emoji>' % (eid, fallback)
    return fallback


_EMOJI_MAP: dict[str, str] = {}

def _load_emoji() -> dict:
    global _EMOJI_MAP
    if not _EMOJI_MAP:
        try:
            from .config import ASSETS
            with (ASSETS / "emoji.json").open(encoding="utf-8") as source:
                _EMOJI_MAP = {k: str(v) for k, v in json.load(source).items()
                              if k and re.fullmatch(r"[0-9]{1,32}", str(v))}
        except Exception:
            _EMOJI_MAP = {}
    return _EMOJI_MAP

def apply_emoji(text: str, enabled: bool = True) -> str:
    """把正文里的 emoji 换成高级会员自定义表情（无权限会由发送端自动降级）。"""
    if not enabled or not text or "<tg-emoji" in text:
        return text
    m = _load_emoji()
    if not m:
        return text
    out = []
    i = 0
    keys = sorted(m.keys(), key=len, reverse=True)
    while i < len(text):
        # 只替换正文，避免把链接属性中的 emoji 替换为标签破坏 HTML。
        if text[i] == "<":
            end = text.find(">", i)
            if end != -1:
                out.append(text[i:end + 1])
                i = end + 1
                continue
        for k in keys:
            if text.startswith(k, i):
                out.append('<tg-emoji emoji-id="%s">%s</tg-emoji>' % (m[k], k))
                i += len(k)
                break
        else:
            out.append(text[i])
            i += 1
    return "".join(out)

def strip_emoji(text: str) -> str:
    """去掉 tg-emoji 标签，保留回退字符。"""
    return _strip_tags(text) if text else text


def _strip_tags(text: str) -> str:
    return re.sub(r'<tg-emoji[^>]*>', '', text).replace('</tg-emoji>', '')

def fmt_ton(v: int | float | str | Decimal) -> str:
    """保留 TON 小数，不使用科学计数；大额整数部分以空格分组。"""
    try:
        value = Decimal(str(v or 0))
    except (InvalidOperation, ValueError):
        return "0"
    if not value.is_finite():
        return "0"
    # Fragment 金额最多九位小数；合理限制外部异常值的格式化开销。
    exponent = value.as_tuple().exponent
    if (abs(value) >= Decimal("1e30") or not isinstance(exponent, int) or exponent < -30
            or len(value.as_tuple().digits) > 100):
        return "0"
    raw = format(value, "f")
    if "." in raw:
        raw = raw.rstrip("0").rstrip(".")
    if abs(value) >= 10000:
        whole, sep, fraction = raw.partition(".")
        raw = format(int(whole), ",").replace(",", " ") + (sep + fraction if sep else "")
    return "0" if raw == "-0" else raw


def left_text(end_iso: str) -> str:
    """剩余时间文本。"""
    if not end_iso:
        return ""
    try:
        e = datetime.datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
        if e.tzinfo is None:
            e = e.replace(tzinfo=datetime.timezone.utc)
    except Exception:
        return ""
    now = datetime.datetime.now(datetime.timezone.utc)
    d = (e - now).total_seconds()
    if d <= 0:
        return "已结束"
    hh = int(d // 3600)
    if hh >= 24:
        return "%d 天 %d 小时" % (hh // 24, hh % 24)
    if hh >= 1:
        return "%d 小时 %d 分" % (hh, int((d % 3600) // 60))
    return "%d 分钟" % max(1, int(d // 60))


def end_text(end_iso: str) -> str:
    """截止时间（北京时间，MM-DD HH:MM）。"""
    if not end_iso:
        return ""
    try:
        e = datetime.datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
        if e.tzinfo is None:
            e = e.replace(tzinfo=datetime.timezone.utc)
        return e.astimezone(TZ).strftime("%m-%d %H:%M")
    except Exception:
        return ""

def _dec(v):
    try:
        return Decimal(str(v))
    except Exception:
        return Decimal(0)

def change_text(old, new) -> str:
    """出价变化：<s>旧价</s> → 新价 (涨幅 · 百分比)。"""
    o, n = _dec(old), _dec(new)
    if o <= 0:
        return "<b>%s TON</b>" % fmt_ton(n)
    body = "<s>%s</s> → <b>%s TON</b>" % (fmt_ton(o), fmt_ton(n))
    if n > o:
        diff = n - o
        pct = (diff / o * 100) if o else Decimal(0)
        body += " <i>+%s · +%s%%</i>" % (fmt_ton(diff), ("%.1f" % pct).rstrip("0").rstrip("."))
    return body

def end_line(end_iso: str, E: dict | None = None) -> str:
    """剩余时间 + 截止时刻一行。"""
    left = left_text(end_iso)
    when = end_text(end_iso)
    if not left:
        return ""
    body = "⏳ 距结束 <u>%s</u>" % left
    if when and left != "已结束":
        body += " <i>· 截止 %s</i>" % when
    return body

def item_line(name: str, price: int, end_iso: str = "") -> str:
    """列表里的一行。"""
    tag = ""
    if pinyin.is_word(name):
        tag = " · ⭐" + h(pinyin.word_text(name))
    lt = left_text(end_iso)
    tail = (" · ⏳" + lt) if lt else ""
    return "<code>@%s</code> · <b>%s</b> TON%s%s" % (h(name), fmt_ton(price), tag, tail)


_ADDR_RE = re.compile(r"[A-Za-z0-9_-]{20,80}")


def addr_line(info, label: str, icon: str = "👤") -> str:
    """钱包地址行：短名 + 深链接（点进去是 tonviewer 的钱包页）。"""
    if not isinstance(info, dict):
        return ""
    addr = str(info.get("addr") or "").strip()
    if not _ADDR_RE.fullmatch(addr):
        return ""
    name = str(info.get("name") or "").strip()[:40]
    # 没有友好名时页面有时会回另一个格式的地址（UQ…/EQ…），统一显示缩写。
    if not name or _ADDR_RE.fullmatch(name):
        name = name[:6] + "…" + name[-4:] if name else (addr[:6] + "…" + addr[-4:])
    return '%s %s <a href="https://tonviewer.com/%s">%s</a>' % (icon, label, addr, h(name))


def event_caption(ev, emoji_ids: dict | None = None) -> str:
    """播报 caption（HTML）：标题 + 用户名 + 引用块详情。"""
    E = emoji_ids or {}
    name = ev["name"]
    etype = ev["etype"]
    old = ev["old_price"] or 0
    new = ev["new_price"] or 0
    extra = {}
    try:
        parsed = json.loads(ev["extra"] or "{}")
        extra = parsed if isinstance(parsed, dict) else {}
    except Exception:
        pass

    word = pinyin.word_text(name)
    py = pinyin.py_text(name)
    detail: list[str] = []
    title = ""
    icon = ""

    if etype == "new_auction":
        icon, title = em("new", "🆕", E), "新开拍卖"
        detail.append(em("money", "💰", E) + " 最低出价 <b>%s TON</b>" % fmt_ton(new))
        if extra.get("buy"):
            detail.append(em("tag", "🏷", E) + " 一口价 <b>%s TON</b>" % fmt_ton(extra["buy"]))
        if extra.get("end"):
            detail.append(end_line(extra["end"], E))
        owner_line = addr_line(extra.get("owner"), "上拍人")
        if owner_line:
            detail.append(owner_line)
    elif etype == "bid_up":
        icon, title = em("bid", "🔥", E), "出价新高"
        detail.append(em("chart", "📈", E) + " " + change_text(old, new))
        if extra.get("buy"):
            detail.append(em("tag", "🏷", E) + " 一口价 <b>%s TON</b>" % fmt_ton(extra["buy"]))
        if extra.get("end"):
            detail.append(end_line(extra["end"], E))
        bidder_line = addr_line(extra.get("bidder"), "跟价人")
        if bidder_line:
            detail.append(bidder_line)
    elif etype == "sold":
        icon, title = em("sold", "✅", E), "拍卖成交"
        detail.append(em("money", "💰", E) + " 成交价 <b>%s TON</b>" % fmt_ton(new or old))
        buyer_line = addr_line(extra.get("buyer"), "拿下", "🏆")
        if buyer_line:
            detail.append(buyer_line)
    elif etype == "to_sale":
        icon, title = em("sale", "🔁", E), "拍卖转买断"
        detail.append(em("tag", "🏷", E) + " 买断价 <b>%s TON</b>" % fmt_ton(new))
        owner_line = addr_line(extra.get("owner"), "上拍人")
        if owner_line:
            detail.append(owner_line)
    elif etype == "ended":
        icon, title = em("end", "⏹", E), "拍卖结束"
        if old:
            detail.append(em("money", "💰", E) + " 最后出价 %s TON" % fmt_ton(old))
    elif etype == "buy_added":
        icon, title = em("buy", "🏷", E), "新加一口价"
        detail.append(em("money", "💰", E) + " 最低出价 %s TON" % fmt_ton(old))
        detail.append(em("tag", "🏷", E) + " 一口价 <b>%s TON</b>" % fmt_ton(new))
    elif etype == "soon":
        label = extra.get("mark") or ""
        icon, title = em("soon", "⏰", E), "拍卖快结束"
        detail.append(em("hourglass", "⏳", E) + " 还剩 <b><u>%s</u></b>" % h(label) +
                      ((" <i>· 截止 %s</i>" % end_text(extra.get("end") or "")) if extra.get("end") else ""))
        detail.append(em("money", "💰", E) + " 最低出价 %s TON" % fmt_ton(new))
        owner_line = addr_line(extra.get("owner"), "上拍人")
        if owner_line:
            detail.append(owner_line)
    else:
        icon, title = "•", h(etype)
        detail.append("%s → %s" % (old, new))

    out = [icon + " <b>" + title + "</b> · " +
           '<a href="https://fragment.com/username/%s"><b>@%s</b></a>' % (quote(str(name), safe=""), h(name))]
    if word:
        out.append(em("star", "⭐", E) + " <b>" + h(word) + "</b>" + ((" · <code>" + h(py) + "</code>") if py else ""))
    elif py:
        out.append("<code>" + h(py) + "</code>")
    out.append("<blockquote>" + "\n".join(detail) + "</blockquote>")
    out.append('<a href="https://fragment.com/username/%s">fragment.com</a> · %s' % (
        quote(str(name), safe=""), datetime.datetime.now(TZ).strftime("%H:%M")))
    return "\n".join(out)
