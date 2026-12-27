# -*- coding: utf-8 -*-
"""权限判定：主管理员 ADMIN_ID 与 settings.admins 追加管理员。"""
from __future__ import annotations

from . import config


def is_admin(uid: int, db) -> bool:
    return bool(uid and (uid == config.ADMIN_ID or uid in (db.settings().get("admins") or [])))
