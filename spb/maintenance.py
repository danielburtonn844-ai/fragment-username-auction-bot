"""Offline/read-only database checks and WAL-safe backup; never starts the bot."""
from __future__ import annotations

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .config import DB_PATH


def connect_readonly(path: Path):
    if not path.is_file():
        raise FileNotFoundError(path)
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)


def inspect_database(path: Path) -> dict:
    with closing(connect_readonly(path)) as conn:
        result = {"integrity": [r[0] for r in conn.execute("PRAGMA quick_check")],
                  "schema_version": conn.execute("PRAGMA user_version").fetchone()[0]}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ("names", "events", "event_deliveries", "broadcast_log", "scans",
                      "users", "targets", "force_join", "audit"):
            if table in tables:
                result[table] = conn.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
        if "events" in tables:
            result["pending_events"] = conn.execute("SELECT COUNT(*) FROM events WHERE sent=0").fetchone()[0]
        return result


def backup_database(path: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    destination.touch(mode=0o600, exist_ok=False)
    try:
        with closing(connect_readonly(path)) as source, closing(sqlite3.connect(destination)) as target:
            source.backup(target)
            if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise RuntimeError("backup integrity check failed")
    except BaseException:
        destination.unlink(missing_ok=True)
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--backup", type=Path, help="new destination file (must not already exist)")
    args = parser.parse_args()
    if args.backup:
        backup_database(args.db, args.backup)
    report = inspect_database(args.db)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["integrity"] != ["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
