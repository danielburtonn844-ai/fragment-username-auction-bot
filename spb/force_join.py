# -*- coding: utf-8 -*-
"""私聊强制关注闸门；查询异常维持原来的失败放行策略。"""
from __future__ import annotations

import html
import logging
import re
import time
from urllib.parse import urlsplit

_CACHE: dict[tuple, tuple[float, bool, tuple[dict, ...]]] = {}
TTL = 60.0
MAX_CACHE = 4096
log = logging.getLogger(__name__)


def invalidate(uid: int | None = None) -> None:
    if uid is None:
        _CACHE.clear()
    else:
        for key in list(_CACHE):
            if key[-1] == uid:
                _CACHE.pop(key, None)


async def check(bot, db, uid: int) -> tuple[bool, list]:
    """返回 (是否放行, 未加入的频道列表)。配置变更立即使旧缓存失效。"""
    if not db.settings().get("force_join_enabled"):
        return True, []
    fj = [dict(row) for row in db.force_join_list()]
    if not fj:
        return True, []
    policy = tuple(sorted((str(f.get("chat_id", "")), str(f.get("title", "")),
                           str(f.get("username", "")), str(f.get("invite_link", ""))) for f in fj))
    key = (id(db), policy, uid)
    tick = time.monotonic()
    hit = _CACHE.get(key)
    if hit and tick - hit[0] < TTL:
        return hit[1], [dict(f) for f in hit[2]]
    miss = []
    failed = False
    for f in fj:
        try:
            member = await bot.get_chat_member(f["chat_id"], uid)
            if member.status in ("left", "kicked") or (
                    member.status == "restricted" and not getattr(member, "is_member", False)):
                miss.append(f)
        except Exception as exc:
            failed = True
            log.warning("membership check failed for chat %s: %s", f["chat_id"], type(exc).__name__)
    ok = not miss
    # 不缓存故障放行，恢复后下一次交互会重新检查。
    if not failed:
        for old_key, value in list(_CACHE.items()):
            if tick - value[0] >= TTL:
                _CACHE.pop(old_key, None)
        if len(_CACHE) >= MAX_CACHE:
            _CACHE.pop(next(iter(_CACHE)))
        _CACHE[key] = (tick, ok, tuple(dict(f) for f in miss))
    return ok, miss


def join_url(f: dict) -> str:
    """只接受 https 的 t.me/telegram.me 邀请链接或合法 @username。"""
    invite = str(f.get("invite_link") or "")
    try:
        parsed = urlsplit(invite)
    except ValueError:
        parsed = urlsplit("")
    if parsed.scheme == "https" and parsed.hostname in ("t.me", "telegram.me") and parsed.path not in ("", "/"):
        return invite
    username = str(f.get("username") or "").lstrip("@")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", username):
        return "https://t.me/" + username
    return ""


def gate_text(miss: list, db):
    """生成关注提示；频道标题是外部文本，必须进行 HTML 转义。"""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    lines = ["🚪 <b>先关注频道再用 👇</b>", ""]
    rows = []
    for f in miss[:20]:
        url = join_url(f)
        title = str(f.get("title") or f.get("username") or f.get("chat_id") or "频道")
        lines.append("📢 " + html.escape(title[:80], quote=False))
        if url:
            rows.append([InlineKeyboardButton("📢 加入 " + title[:30], url=url)])
        else:
            lines.append("（此频道暂无可用加入链接，请联系管理员）")
    if len(miss) > 20:
        lines.append("还有 %d 个频道，完成本页后再次检查可继续查看。" % (len(miss) - 20))
    rows.append([InlineKeyboardButton("✅ 我已加入", callback_data="m:chk")])
    lines += ["", "关注后点「我已加入」"]
    return "\n".join(lines), InlineKeyboardMarkup(rows)
