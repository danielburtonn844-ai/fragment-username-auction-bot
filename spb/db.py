# -*- coding: utf-8 -*-
"""SQLite 数据层（WAL）。"""
from __future__ import annotations

import json
import copy
from typing import Any
import logging
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path

from .config import DB_PATH, DEFAULT_SETTINGS, validate_setting

log = logging.getLogger(__name__)
# 结构版本：只增量建表/建索引；库版本高于程序时拒绝启动，避免旧代码误写新库。
SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS names(
  name TEXT PRIMARY KEY,
  status TEXT DEFAULT '',
  minbid INTEGER DEFAULT 0,
  buy INTEGER DEFAULT 0,
  end_at TEXT DEFAULT '',
  is_word INTEGER DEFAULT 0,
  py TEXT DEFAULT '',
  zh TEXT DEFAULT '',
  first_seen INTEGER,
  last_seen INTEGER,
  updated_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_names_status ON names(status, minbid);
CREATE INDEX IF NOT EXISTS idx_names_word_price ON names(status, is_word, minbid, name);
CREATE TABLE IF NOT EXISTS price_history(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, ts INTEGER,
  status TEXT, minbid INTEGER, buy INTEGER
);
CREATE INDEX IF NOT EXISTS idx_ph_name ON price_history(name, ts);
CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, name TEXT, etype TEXT,
  old_price INTEGER DEFAULT 0, new_price INTEGER DEFAULT 0, extra TEXT DEFAULT '',
  fp TEXT UNIQUE, sent INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_events_sent ON events(sent, id);
CREATE TABLE IF NOT EXISTS event_deliveries(
  event_id INTEGER NOT NULL, chat_id TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'pending', attempts INTEGER NOT NULL DEFAULT 0,
  next_attempt REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '',
  message_id INTEGER NOT NULL DEFAULT 0, updated_at INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(event_id, chat_id)
);
CREATE INDEX IF NOT EXISTS idx_deliveries_pending ON event_deliveries(state, next_attempt, event_id);
CREATE TABLE IF NOT EXISTS users(
  user_id INTEGER PRIMARY KEY, username TEXT, first_seen INTEGER,
  last_seen INTEGER, blocked INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_users_last_seen ON users(last_seen DESC, user_id DESC);
CREATE TABLE IF NOT EXISTS targets(
  chat_id TEXT PRIMARY KEY, title TEXT, kind TEXT DEFAULT 'broadcast',
  enabled INTEGER DEFAULT 1, added_by INTEGER, added_at INTEGER
);
CREATE TABLE IF NOT EXISTS force_join(
  chat_id TEXT PRIMARY KEY, title TEXT, username TEXT, invite_link TEXT
);
CREATE TABLE IF NOT EXISTS broadcast_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, chat_id TEXT,
  event_id INTEGER, message_id INTEGER, ok INTEGER, err TEXT
);
CREATE INDEX IF NOT EXISTS idx_broadcast_delivery ON broadcast_log(event_id, chat_id, ok, id);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, actor INTEGER,
  action TEXT, detail TEXT
);
CREATE TABLE IF NOT EXISTS scans(
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, kind TEXT,
  duration_ms INTEGER, requests INTEGER, rows INTEGER, events INTEGER, error TEXT
);
CREATE TABLE IF NOT EXISTS soon_sent(name TEXT, mark TEXT, PRIMARY KEY(name, mark));
CREATE TABLE IF NOT EXISTS preload_state(k TEXT PRIMARY KEY, v TEXT);
"""


_UNSET = object()


def now() -> int:
    return int(time.time())


class DB:
    def __init__(self, path=DB_PATH):
        self.path = Path(path) if str(path) != ":memory:" else None
        if self.path:
            self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Synchronous, short transactions stay on the owning asyncio thread.
        self.conn = sqlite3.connect(str(path), timeout=10)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        self.conn.execute("PRAGMA busy_timeout=10000")
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            self.conn.close()
            raise RuntimeError(
                "database schema version %d is newer than supported %d" % (version, SCHEMA_VERSION))
        self._apply_schema()
        self._settings = None
        self._transaction_depth = 0
        self._savepoint_id = 0

    def _apply_schema(self) -> None:
        """Apply the additive schema in ONE transaction; a failure leaves the DB untouched."""
        statements = [stmt.strip() for stmt in SCHEMA.split(";") if stmt.strip()]
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            for stmt in statements:
                self.conn.execute(stmt)
            self.conn.execute("PRAGMA user_version=%d" % SCHEMA_VERSION)
        except BaseException:
            self.conn.rollback()
            raise
        self.conn.commit()

    # ---------- settings ----------
    def settings(self, reload: bool = False) -> dict:
        if self._settings is None or reload:
            d: dict[str, Any] = copy.deepcopy(DEFAULT_SETTINGS)
            loaded = {}
            # Range validation uses a neutral price pair so persisted rows are
            # checked independently of each other.
            merged = dict(d, min_ton=1, max_ton=100000)
            for r in self.conn.execute("SELECT k, v FROM settings"):
                try:
                    value = json.loads(r["v"])
                    validate_setting(r["k"], value, merged)
                    loaded[r["k"]] = value
                except (TypeError, ValueError):
                    log.warning("Ignoring invalid persisted setting %s", r["k"])
            if loaded.get("min_ton", d["min_ton"]) > loaded.get("max_ton", d["max_ton"]):
                loaded.pop("min_ton", None)
                loaded.pop("max_ton", None)
                log.warning("Invalid persisted price range; using defaults")
            if "events" in loaded:
                loaded["events"] = dict(d["events"], **loaded["events"])
            d.update(loaded)
            self._settings = d
        return copy.deepcopy(self._settings)

    def set_setting(self, k: str, v) -> None:
        validate_setting(k, v, self.settings())
        self.conn.execute(
            "INSERT INTO settings(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (k, json.dumps(v, ensure_ascii=False)),
        )
        self.commit()
        self._settings = None

    def audit(self, actor: int, action: str, detail: str = "") -> None:
        self.conn.execute(
            "INSERT INTO audit(ts,actor,action,detail) VALUES(?,?,?,?)",
            (now(), actor, action, detail),
        )
        self.commit()

    # ---------- names ----------
    def get_name(self, name: str):
        return self.conn.execute("SELECT * FROM names WHERE name=?", (name,)).fetchone()

    def upsert_name(self, name: str, status: str, minbid: int, buy: int, end_at: str,
                    is_word: int, py: str, zh: str, ts: int | None = None, cur=_UNSET) -> None:
        ts = ts or now()
        if cur is _UNSET:
            cur = self.get_name(name)
        if cur is None:
            self.conn.execute(
                "INSERT INTO names(name,status,minbid,buy,end_at,is_word,py,zh,first_seen,last_seen,updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (name, status, minbid, buy, end_at, is_word, py, zh, ts, ts, ts),
            )
        else:
            self.conn.execute(
                "UPDATE names SET status=?,minbid=?,buy=?,end_at=?,is_word=?,py=?,zh=?,last_seen=?,updated_at=?"
                " WHERE name=?",
                (status, minbid, buy, end_at, is_word, py, zh, ts, ts, name),
            )

    def add_history(self, name: str, status: str, minbid: int, buy: int, ts: int | None = None) -> None:
        self.conn.execute(
            "INSERT INTO price_history(name,ts,status,minbid,buy) VALUES(?,?,?,?,?)",
            (name, ts or now(), status, minbid, buy),
        )

    # ---------- events ----------
    def add_event(self, name: str, etype: str, old_price: int, new_price: int,
                  extra: dict | None = None, ts: int | None = None) -> bool:
        switches = self.settings()["events"]
        if etype == "new_auction":
            if not (switches.get("new_auction", True) or (
                    switches.get("word_new", True) and (extra or {}).get("is_word"))):
                return False
        elif not switches.get(etype, True):
            return False
        ts = now() if ts is None else ts
        ex = extra or {}
        mark = ex.get("mark_key", "")
        # 同一名字同一小时可能重开一场同价拍卖（或再次成交），把拍卖结束时间等
        # 身份字段并入指纹，避免把新一轮事件当成重复吞掉。
        ident = ex.get("end") or ex.get("bulk") or ""
        fp = "%s|%s|%s|%s|%s|%s|%d" % (name, etype, old_price, new_price, mark, ident, ts // 3600)
        cur = self.conn.execute(
            "INSERT OR IGNORE INTO events(ts,name,etype,old_price,new_price,extra,fp,sent)"
            " VALUES(?,?,?,?,?,?,?,0)",
            (ts, name, etype, old_price, new_price,
             json.dumps(extra or {}, ensure_ascii=False), fp),
        )
        return cur.rowcount > 0

    def pending_events(self, limit: int = 200):
        return self.conn.execute(
            "SELECT * FROM events WHERE sent=0 ORDER BY id LIMIT ?", (limit,)
        ).fetchall()

    def mark_event_sent(self, eid: int) -> None:
        self.conn.execute("UPDATE events SET sent=1 WHERE id=?", (eid,))

    # ---------- targets ----------
    def targets(self, kind: str | None = None):
        if kind:
            return self.conn.execute(
                "SELECT * FROM targets WHERE enabled=1 AND kind IN (?, 'both') ORDER BY added_at", (kind,)
            ).fetchall()
        return self.conn.execute("SELECT * FROM targets ORDER BY added_at").fetchall()

    def add_target(self, chat_id: str, title: str, kind: str, added_by: int) -> None:
        if kind not in {"broadcast", "rank"}:
            raise ValueError("target kind must be broadcast or rank")
        self.conn.execute(
            "INSERT INTO targets(chat_id,title,kind,enabled,added_by,added_at) VALUES(?,?,?,1,?,?)"
            " ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, "
            "kind=CASE WHEN targets.kind=excluded.kind THEN excluded.kind ELSE 'both' END, enabled=1",
            (chat_id, title, kind, added_by, now()),
        )
        self.commit()

    def del_target(self, chat_id: str) -> None:
        self.conn.execute("DELETE FROM targets WHERE chat_id=?", (chat_id,))
        self.commit()

    def toggle_target(self, chat_id: str) -> int:
        r = self.conn.execute("SELECT enabled FROM targets WHERE chat_id=?", (chat_id,)).fetchone()
        if not r:
            return 0
        v = 0 if r["enabled"] else 1
        self.conn.execute("UPDATE targets SET enabled=? WHERE chat_id=?", (v, chat_id))
        self.commit()
        return v

    # ---------- force join ----------
    def force_join_list(self):
        return self.conn.execute("SELECT * FROM force_join").fetchall()

    def add_force_join(self, chat_id: str, title: str, username: str = "", invite: str = "") -> None:
        self.conn.execute(
            "INSERT INTO force_join(chat_id,title,username,invite_link) VALUES(?,?,?,?)"
            " ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, username=excluded.username, invite_link=excluded.invite_link",
            (chat_id, title, username, invite),
        )
        self.commit()

    def del_force_join(self, chat_id: str) -> None:
        self.conn.execute("DELETE FROM force_join WHERE chat_id=?", (chat_id,))
        self.commit()

    # ---------- misc ----------
    def add_scan(self, kind: str, duration_ms: int, requests: int, rows: int, events: int, error: str = "") -> None:
        self.conn.execute(
            "INSERT INTO scans(ts,kind,duration_ms,requests,rows,events,error) VALUES(?,?,?,?,?,?,?)",
            (now(), kind, duration_ms, requests, rows, events, error),
        )
        self.commit()

    def log_broadcast(self, chat_id: str, event_id: int, message_id: int, ok: int, err: str = "") -> None:
        self.conn.execute(
            "INSERT INTO broadcast_log(ts,chat_id,event_id,message_id,ok,err) VALUES(?,?,?,?,?,?)",
            (now(), str(chat_id), event_id, message_id, ok, err[:200]),
        )
        self.commit()

    def touch_user(self, user_id: int, username: str = "") -> None:
        # 用户名只在本次非空时覆盖，避免一次无名更新把已有 @username 抹掉。
        self.conn.execute(
            "INSERT INTO users(user_id,username,first_seen,last_seen) VALUES(?,?,?,?)"
            " ON CONFLICT(user_id) DO UPDATE SET last_seen=excluded.last_seen,"
            " username=CASE WHEN excluded.username!='' THEN excluded.username ELSE users.username END",
            (user_id, username or "", now(), now()),
        )
        self.commit()

    # ---------- users（管理后台） ----------
    def get_user(self, user_id: int):
        return self.conn.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()

    def is_user_blocked(self, user_id: int) -> bool:
        row = self.conn.execute("SELECT blocked FROM users WHERE user_id=?", (user_id,)).fetchone()
        return bool(row and row["blocked"])

    def set_user_blocked(self, user_id: int, blocked: bool) -> bool:
        cur = self.conn.execute(
            "UPDATE users SET blocked=? WHERE user_id=?", (1 if blocked else 0, user_id))
        self.commit()
        return cur.rowcount > 0

    def count_users(self) -> int:
        return self.conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]

    def count_blocked_users(self) -> int:
        return self.conn.execute("SELECT COUNT(*) c FROM users WHERE blocked=1").fetchone()["c"]

    def count_users_active_since(self, ts: int) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) c FROM users WHERE last_seen >= ?", (ts,)).fetchone()["c"]

    def list_users(self, limit: int = 15, offset: int = 0):
        return self.conn.execute(
            "SELECT * FROM users ORDER BY COALESCE(last_seen, 0) DESC, user_id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()

    def search_users(self, query: str, limit: int = 10):
        """按用户 ID 或用户名模糊查找；LIKE 通配符按字面量处理。"""
        query = (query or "").strip().lstrip("@")
        if not query:
            return []
        escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        like = "%" + escaped + "%"
        exact = int(query) if query.isdigit() and len(query) <= 18 else -1
        return self.conn.execute(
            "SELECT * FROM users WHERE CAST(user_id AS TEXT) LIKE ? ESCAPE '\\'"
            " OR username LIKE ? ESCAPE '\\'"
            " ORDER BY (user_id = ?) DESC, COALESCE(last_seen, 0) DESC, user_id DESC LIMIT ?",
            (like, like, exact, limit),
        ).fetchall()

    # ---------- audit ----------
    def count_audit(self) -> int:
        return self.conn.execute("SELECT COUNT(*) c FROM audit").fetchone()["c"]

    def list_audit(self, limit: int = 12, offset: int = 0):
        return self.conn.execute(
            "SELECT * FROM audit ORDER BY id DESC LIMIT ? OFFSET ?", (limit, offset)
        ).fetchall()

    def commit(self) -> None:
        if not self._transaction_depth:
            self.conn.commit()

    @contextmanager
    def transaction(self):
        """Atomic synchronous unit of work; never keep this open across await."""
        if not self._transaction_depth and self.conn.in_transaction:
            raise RuntimeError("pending writes exist; commit or rollback before entering transaction()")
        self._savepoint_id += 1
        name = "spb_%d" % self._savepoint_id
        self.conn.execute("SAVEPOINT " + name)
        self._transaction_depth += 1
        try:
            yield self
        except BaseException:
            self.conn.execute("ROLLBACK TO SAVEPOINT " + name)
            self.conn.execute("RELEASE SAVEPOINT " + name)
            self._settings = None
            raise
        else:
            self.conn.execute("RELEASE SAVEPOINT " + name)
        finally:
            self._transaction_depth -= 1

    def backup(self, destination) -> Path:
        """SQLite online backup includes committed WAL pages; never copy a live db file."""
        if self._transaction_depth or self.conn.in_transaction:
            raise RuntimeError("commit the current transaction before backup")
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        # Exclusive creation prevents accidentally overwriting an earlier backup.
        target.touch(exist_ok=False, mode=0o600)
        try:
            with closing(sqlite3.connect(str(target))) as out:
                self.conn.backup(out)
                if out.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise RuntimeError("backup integrity check failed")
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target

    def close(self) -> None:
        self.conn.close()
