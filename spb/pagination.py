# -*- coding: utf-8 -*-
"""列表分页：页码容错、钳制与上一页/下一页按钮。"""
from __future__ import annotations

from .ui import btn


def parse_page(value) -> int:
    """兼容旧按钮与异常页码，避免超出 SQLite OFFSET 整数范围。"""
    try:
        page = int(value)
    except (TypeError, ValueError):
        return 0
    return page if 0 <= page <= 2**31 - 1 else 0


def clamp_page(page: int, total: int, size: int) -> tuple[int, int]:
    pages = max(1, (total + size - 1) // size)
    return min(max(0, parse_page(page)), pages - 1), pages


def page_nav(page: int, pages: int, prefix: str) -> list:
    nav = []
    if page > 0:
        nav.append(btn("⬅️ 上一页", "%s:p:%d" % (prefix, page - 1)))
    if page + 1 < pages:
        nav.append(btn("下一页 ➡️", "%s:p:%d" % (prefix, page + 1)))
    return [nav] if nav else []


def slice_page(rows, page: int, size: int):
    """内存列表分页（目标/强制关注等小表沿用原行为）。"""
    total = len(rows)
    page, pages = clamp_page(page, total, size)
    return rows[page * size:(page + 1) * size], total, page, pages
