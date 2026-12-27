# -*- coding: utf-8 -*-
"""管理面板手动备份：SQLite 在线快照、完整性校验与旧快照轮换。"""
from __future__ import annotations

import datetime
import re
import threading
from pathlib import Path

from . import config

TZ = datetime.timezone(datetime.timedelta(hours=8))
KEEP = 7
BACKUP_NAME = re.compile(r"bot-\d{8}-\d{6}(?:-\d+)?\.db\Z")
_LOCK = threading.Lock()


def next_path(directory: Path | None = None) -> Path:
    directory = Path(directory or config.BACKUPS)
    stamp = datetime.datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
    candidate = directory / ("bot-%s.db" % stamp)
    suffix = 2
    while candidate.exists():
        candidate = directory / ("bot-%s-%d.db" % (stamp, suffix))
        suffix += 1
    return candidate


def prune(directory: Path, keep: int = KEEP) -> list[Path]:
    """只轮换本模块命名的快照，不碰维护工具或人工放置的其他备份。"""
    if keep < 1:
        return []
    files = sorted(
        (p for p in directory.iterdir() if p.is_file() and BACKUP_NAME.fullmatch(p.name)),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
    )
    removed = []
    for old in files[:-keep]:
        try:
            old.unlink()
            removed.append(old)
        except OSError:
            pass
    return removed


def create(db, directory: Path | None = None, keep: int = KEEP) -> Path:
    directory = Path(directory or config.BACKUPS)
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with _LOCK:
        path = next_path(directory)
        db.backup(path)  # 内置 quick_check 校验，失败自动删除半成品
        prune(directory, keep)
        return path


def human_size(size: int) -> str:
    if size >= 1024 * 1024:
        return "%.1f MB" % (size / 1024 / 1024)
    if size >= 1024:
        return "%.1f KB" % (size / 1024)
    return "%d B" % size
