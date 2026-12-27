"""Upgrade the exact supplied SQLite schema, preserving every preexisting row."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from spb.db import DB


def snapshot(conn):
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {table: [tuple(r) for r in conn.execute('SELECT * FROM ' + table + ' ORDER BY rowid')] for table in tables}


class MigrationTests(unittest.TestCase):
    def test_exact_v1_schema_and_all_existing_rows_survive_two_upgrades(self):
        schema = (Path(__file__).parent / 'fixtures/schema_v1.sql').read_text()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'legacy.db'
            source = sqlite3.connect(path)
            source.executescript(schema)
            source.execute("INSERT INTO names VALUES('beijing','On auction',25,100,'2027-01-01T00:00:00Z',1,'bei+jing','北京',1,2,3)")
            source.execute("INSERT INTO price_history(name,ts,status,minbid,buy) VALUES('beijing',2,'On auction',25,100)")
            source.executemany('INSERT INTO settings VALUES(?,?)', [('min_ton','20'),('max_ton','200'),('events',json.dumps({'soon':False}))])
            source.execute("INSERT INTO events VALUES(1,2,'beijing','new_auction',0,25,'{}','pending',0)")
            source.execute("INSERT INTO events VALUES(2,2,'shanghai','new_auction',0,25,'{}','already-terminal',1)")
            source.execute("INSERT INTO targets VALUES('-1001','Example','broadcast',1,123,1)")
            source.execute("INSERT INTO force_join VALUES('-1002','Channel','example','')")
            source.execute("INSERT INTO users VALUES(123,'example',1,2,0)")
            source.execute("INSERT INTO audit VALUES(1,1,123,'example','detail')")
            source.execute("INSERT INTO scans VALUES(1,1,'fast',100,411,10,1,'')")
            source.execute("INSERT INTO broadcast_log VALUES(1,2,'-1001',1,99,1,'')")
            source.execute("INSERT INTO soon_sent VALUES('beijing','3h')")
            source.executemany('INSERT INTO preload_state VALUES(?,?)', [('idx','150'),('round','1'),('seeded','1')])
            source.commit()
            before = snapshot(source)
            source.close()
            for _ in range(2):
                db = DB(path)
                after = snapshot(db.conn)
                self.assertEqual({key:after[key] for key in before}, before)
                self.assertEqual(after['event_deliveries'], [])
                self.assertEqual(db.settings()['min_ton'], 20)
                self.assertFalse(db.settings()['events']['soon'])
                self.assertEqual(db.conn.execute('PRAGMA quick_check').fetchone()[0], 'ok')
                db.close()


class SchemaRollbackTests(unittest.TestCase):
    def test_failed_schema_application_rolls_back_and_keeps_old_version(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from spb import db as dbmod

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rollback.db"
            first = dbmod.DB(path)
            first.close()
            # 让 schema 中途出现非法语句：已有表必须保留、user_version 不得前移。
            with patch.object(dbmod, "SCHEMA", dbmod.SCHEMA + "\nCREATE TABLE broken(;"), \
                    patch.object(dbmod, "SCHEMA_VERSION", 3):
                with self.assertRaises(sqlite3.OperationalError):
                    dbmod.DB(path)
            conn = sqlite3.connect(path)
            try:
                self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 2)
                names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
                self.assertIn("names", names)
                self.assertNotIn("broken", names)
            finally:
                conn.close()
