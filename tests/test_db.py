import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from spb.db import DB
from spb.maintenance import backup_database, inspect_database


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "bot.db"
        self.db = DB(self.path)

    def tearDown(self):
        self.db.close()
        self.temp.cleanup()

    def test_settings_are_defensive_and_merge_partial_events(self):
        st = self.db.settings()
        st["events"]["sold"] = False
        self.assertTrue(self.db.settings()["events"]["sold"])
        self.db.set_setting("events", {"sold": False})
        self.assertFalse(self.db.settings()["events"]["sold"])
        self.assertTrue(self.db.settings()["events"]["soon"])

    def test_invalid_settings_cannot_break_worker_loops(self):
        for key, value in (("min_ton", 101), ("max_ton", 9), ("scan_interval", 0),
                           ("scan_interval", True), ("rank_times", ["25:00"]),
                           ("rank_times", ["09:00", "09:00"]), ("rank_top", -1),
                           ("events", {"soon": 1}), ("admins", [True]),
                           ("admins", [10**100]), ("force_join_chat", "1" * 5000),
                           ("force_join_chat", "4503599627370496"),
                           ("emoji_ids", {"new": '\"bad'}), ("unknown", 1)):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                self.db.set_setting(key, value)
        self.db.conn.execute("INSERT INTO settings VALUES('scan_interval','\"oops\"')")
        self.db.conn.execute("INSERT INTO settings VALUES('min_ton','500')")
        self.db.conn.execute("INSERT INTO settings VALUES('max_ton','200')")
        self.db.commit()
        st = self.db.settings(reload=True)
        self.assertEqual((st["scan_interval"], st["min_ton"], st["max_ton"]), (30, 10, 100))

    def test_transaction_rollback_includes_history_events_and_settings(self):
        with self.assertRaisesRegex(RuntimeError, "fail"):
            with self.db.transaction():
                self.db.upsert_name("beijing", "On auction", 10, 0, "", 1, "bei+jing", "北京")
                self.db.add_history("beijing", "On auction", 10, 0)
                self.db.add_event("beijing", "new_auction", 0, 10)
                self.db.set_setting("rank_enabled", False)
                self.db.commit()
                raise RuntimeError("fail")
        self.assertIsNone(self.db.get_name("beijing"))
        self.assertEqual(len(self.db.pending_events()), 0)
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0], 0)
        self.assertTrue(self.db.settings()["rank_enabled"])

    def test_nested_transaction_can_rollback_inner_only(self):
        with self.db.transaction():
            self.db.set_setting("rank_enabled", False)
            try:
                with self.db.transaction():
                    self.db.set_setting("rank_top", 25)
                    raise ValueError("inner")
            except ValueError:
                pass
        self.assertFalse(self.db.settings()["rank_enabled"])
        self.assertEqual(self.db.settings()["rank_top"], 10)

    def test_root_transaction_rejects_uncommitted_external_writes(self):
        self.db.add_event("beijing", "new_auction", 0, 10)
        with self.assertRaisesRegex(RuntimeError, "pending writes"):
            with self.db.transaction():
                self.fail("transaction should not silently adopt an implicit transaction")
        self.db.commit()
        with self.db.transaction():
            self.db.set_setting("rank_enabled", False)
        self.db.close()
        self.db = DB(self.path)
        self.assertFalse(self.db.settings()["rank_enabled"])

    def test_event_switches_and_fractional_fingerprint(self):
        self.db.set_setting("events", {"new_auction": False, "word_new": True, "sold": False})
        self.assertFalse(self.db.add_event("x", "new_auction", 0, 10.5, {"is_word": 0}))
        self.assertTrue(self.db.add_event("beijing", "new_auction", 0, 10.5, {"is_word": 1}, ts=100))
        self.assertTrue(self.db.add_event("beijing", "new_auction", 0, 10.6, {"is_word": 1}, ts=100))
        self.assertFalse(self.db.add_event("beijing", "new_auction", 0, 10.5, {"is_word": 1}, ts=100))
        self.assertFalse(self.db.add_event("beijing", "sold", 10.5, 20))

    def test_legacy_database_upgrade_is_additive_and_idempotent(self):
        self.db.upsert_name("beijing", "On auction", 15, 0, "", 1, "bei+jing", "北京")
        self.db.commit()
        self.db.close()
        self.db = DB(self.path)
        self.assertEqual(self.db.get_name("beijing")["minbid"], 15)
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM event_deliveries").fetchone()[0], 0)
        self.assertEqual(self.db.conn.execute("PRAGMA quick_check").fetchone()[0], "ok")

    def test_wal_backup_and_readonly_inspection(self):
        self.db.touch_user(123, "example")
        destination = Path(self.temp.name) / "backup.db"
        self.db.backup(destination)
        with sqlite3.connect(destination) as saved:
            self.assertEqual(saved.execute("SELECT user_id FROM users").fetchone()[0], 123)
        with self.assertRaises(FileExistsError):
            self.db.backup(destination)
        before = set(r[0] for r in self.db.conn.execute("SELECT name FROM sqlite_master"))
        self.assertEqual(inspect_database(self.path)["integrity"], ["ok"])
        other = Path(self.temp.name) / "readonly-backup.db"
        backup_database(self.path, other)
        after = set(r[0] for r in self.db.conn.execute("SELECT name FROM sqlite_master"))
        self.assertEqual(before, after)
        self.assertEqual(inspect_database(other)["integrity"], ["ok"])

    def test_invalid_persisted_json_falls_back(self):
        self.db.conn.execute("INSERT INTO settings VALUES('events',?)", (json.dumps([]),))
        self.assertTrue(self.db.settings(reload=True)["events"]["sold"])

    def test_target_can_receive_both_broadcasts_and_ranks(self):
        self.db.add_target("-1001234567890", "Example", "broadcast", 123)
        self.db.add_target("-1001234567890", "Example", "rank", 123)
        self.assertEqual(len(self.db.targets()), 1)
        self.assertEqual(self.db.targets()[0]["kind"], "both")
        self.assertEqual(len(self.db.targets("broadcast")), 1)
        self.assertEqual(len(self.db.targets("rank")), 1)
        self.db.add_target("-1001234567890", "Example", "broadcast", 123)
        self.assertEqual(self.db.targets()[0]["kind"], "both")
        self.db.toggle_target("-1001234567890")
        self.assertFalse(self.db.targets("broadcast"))
        self.assertFalse(self.db.targets("rank"))

    def test_backup_failure_removes_partial_destination(self):
        self.db.conn.execute("INSERT INTO users(user_id,username) VALUES(123,'test')")
        self.db.commit()
        from unittest.mock import patch
        destination = Path(self.temp.name) / "partial.db"
        with patch("spb.maintenance.connect_readonly", side_effect=RuntimeError("simulated failure")):
            with self.assertRaisesRegex(RuntimeError, "simulated failure"):
                backup_database(self.path, destination)
        self.assertFalse(destination.exists())

    def test_reopened_auction_same_price_same_hour_is_not_deduped(self):
        self.assertTrue(self.db.add_event("shuanxi", "new_auction", 0, 25,
                                          {"end": "2026-12-27T10:00:00+00:00", "is_word": 1}, ts=1000))
        self.assertTrue(self.db.add_event("shuanxi", "new_auction", 0, 25,
                                          {"end": "2026-12-27T12:00:00+00:00", "is_word": 1}, ts=1100))
        self.assertFalse(self.db.add_event("shuanxi", "new_auction", 0, 25,
                                           {"end": "2026-12-27T12:00:00+00:00", "is_word": 1}, ts=1200))
