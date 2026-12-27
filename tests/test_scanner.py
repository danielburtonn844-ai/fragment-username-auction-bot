import asyncio
import datetime
import unittest
from unittest.mock import patch

from spb.db import DB
from spb.fragment import Blocked
from spb.scanner import Scanner


def auction(name="beijing", price=20, end="", **extra):
    return {"name": name, "status": "On auction", "price": price, "end": end, **extra}


class FakeFragment:
    concurrency = 2
    def __init__(self, handler=None):
        self.calls = []
        self.handler = handler
    async def search(self, query, filter_="", sort=""):
        self.calls.append((query, filter_, sort))
        return self.handler(query, filter_, sort) if self.handler else []


class ScannerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = DB(":memory:")
        self.addCleanup(self.db.close)
        self.frag = FakeFragment()
        self.scanner = Scanner(self.db, self.frag)
        self.syllables = patch("spb.scanner.SYL", {"bei", "shang"})
        self.syllables.start()
        self.addCleanup(self.syllables.stop)

    def seed(self, row=None):
        row = row or auction()
        self.scanner.apply_rows({row["name"]: row}, seed=True)

    def events(self):
        return self.db.conn.execute("SELECT * FROM events").fetchall()

    async def test_search_failure_never_turns_auction_into_ended(self):
        self.seed()
        def fail(*args):
            raise OSError("connection reset")
        self.frag.handler = fail
        with self.assertRaises(OSError):
            await self.scanner.fast_scan()
        self.assertEqual(self.db.get_name("beijing")["status"], "On auction")
        self.assertEqual(self.events(), [])
        self.assertFalse(self.scanner.state["running"])

    async def test_partial_block_discards_all_results_and_counts_failure_once(self):
        def handler(query, filter_, sort):
            if query == "shang":
                raise Blocked("429")
            return [auction()]
        self.frag.handler = handler
        with self.assertRaises(Blocked):
            await self.scanner.fast_scan()
        self.assertIsNone(self.db.get_name("beijing"))
        self.assertEqual(self.scanner.fail_count, 1)

    async def test_missing_results_preserve_last_known_status(self):
        self.seed()
        await self.scanner.fast_scan()
        self.assertEqual(self.db.get_name("beijing")["status"], "On auction")
        self.assertEqual(self.events(), [])
        self.assertIn(("beijing", "", ""), self.frag.calls)
        scan = self.db.conn.execute("SELECT * FROM scans ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual(scan["requests"], 6)

    async def test_explicit_available_confirms_auction_ended(self):
        self.seed()
        self.frag.handler = lambda q, f, s: ([{"name": q, "status": "Available", "price": 0}]
                                              if q == "beijing" and f == "" else [])
        self.assertEqual(await self.scanner.fast_scan(), 1)
        self.assertEqual(self.db.get_name("beijing")["status"], "Available")
        self.assertEqual(self.events()[0]["etype"], "ended")

    def test_unknown_status_does_not_overwrite_known_auction(self):
        self.seed()
        self.scanner.apply_rows({"beijing": {"status": "", "price": 0}})
        self.assertEqual(self.db.get_name("beijing")["status"], "On auction")
        self.assertEqual(self.events(), [])

    def test_batch_update_rolls_back_on_invalid_row(self):
        with self.assertRaises(ValueError):
            self.scanner.apply_rows({"beijing": auction(), "shanghai": auction("shanghai", -10)})
        self.assertIsNone(self.db.get_name("beijing"))
        self.assertEqual(self.events(), [])

    def test_fractional_bid_and_explicit_buy_removal(self):
        self.seed(auction(price=10.25, buy=30.5))
        self.assertEqual(self.db.get_name("beijing")["minbid"], 10.25)
        self.scanner.apply_rows({"beijing": auction(price=10.75, buy=0)})
        self.assertEqual(self.db.get_name("beijing")["buy"], 0)
        self.assertEqual(self.events()[0]["new_price"], 10.75)

    def test_absent_buy_preserves_detail_only_in_same_auction_status(self):
        self.seed(auction(buy=50))
        self.scanner.apply_rows({"beijing": auction(price=25)})
        self.assertEqual(self.db.get_name("beijing")["buy"], 50)
        self.scanner.apply_rows({"beijing": {"status": "For sale", "price": 70}})
        self.scanner.apply_rows({"beijing": auction(price=20)})
        self.assertEqual(self.db.get_name("beijing")["buy"], 0)

    async def test_preload_failure_leaves_cursor_and_database_unchanged(self):
        def handler(q, f, s):
            if q == "shanghai":
                raise Blocked("slow down")
            return [auction(q)]
        self.frag.handler = handler
        with patch("spb.scanner.subset57", return_value=["beijing", "shanghai"]):
            with self.assertRaises(Blocked):
                await self.scanner.preload_step(2)
        self.assertEqual(self.scanner._pstate()["idx"], 0)
        self.assertEqual(self.scanner._pstate()["seeded"], 0)
        self.assertIsNone(self.db.get_name("beijing"))

    async def test_preload_completion_is_atomic_and_seeded(self):
        self.frag.handler = lambda q, f, s: [auction(q)]
        with patch("spb.scanner.subset57", return_value=["beijing", "shanghai"]):
            result = await self.scanner.preload_step(2)
        self.assertTrue(result["done"])
        self.assertEqual(self.scanner._pstate(), {"idx": 0, "round": 1, "seeded": 1})
        self.assertEqual(self.events(), [])

    async def test_preload_second_round_wraps_without_extra_empty_day(self):
        self.scanner._set_pstate(idx=1, seeded=1, round=1)
        with patch("spb.scanner.subset57", return_value=["beijing", "shanghai"]):
            await self.scanner.preload_step(2)
        self.assertEqual(self.scanner._pstate(), {"idx": 0, "round": 2, "seeded": 1})

    async def test_preload_seed_keeps_bid_events_for_previously_tracked_names(self):
        self.seed(auction(price=20))
        self.frag.handler = lambda q, f, s: [auction(q, price=25)]
        with patch("spb.scanner.subset57", return_value=["beijing", "shanghai"]):
            await self.scanner.preload_step(2)
        self.assertEqual([(r["name"], r["etype"]) for r in self.events()], [("beijing", "bid_up")])

    async def test_preload_cursor_failure_rolls_back_name_and_history(self):
        self.frag.handler = lambda q, f, s: [auction(q)]
        original = self.scanner._set_pstate
        def fail_after_write(**kwargs):
            original(**kwargs)
            raise RuntimeError("disk failure")
        with patch("spb.scanner.subset57", return_value=["beijing"]), patch.object(
                self.scanner, "_set_pstate", side_effect=fail_after_write):
            with self.assertRaises(RuntimeError):
                await self.scanner.preload_step(1)
        self.assertIsNone(self.db.get_name("beijing"))
        self.assertEqual(self.scanner._pstate()["idx"], 0)
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM price_history").fetchone()[0], 0)

    async def test_enrichment_never_holds_write_transaction_across_network_await(self):
        self.scanner.apply_rows({"beijing": auction(), "shanghai": auction("shanghai")})
        calls = []
        async def detail(name):
            self.assertFalse(self.db.conn.in_transaction)
            calls.append(name)
            return {"status": "On auction", "buy": 50.25}
        self.frag.detail = detail
        await self.scanner.enrich_new()
        self.assertEqual(calls, ["beijing", "shanghai"])
        self.assertFalse(self.db.conn.in_transaction)
        self.assertEqual(self.db.get_name("shanghai")["buy"], 50.25)

    async def test_enrichment_does_not_use_price_from_sold_detail(self):
        self.scanner.apply_rows({"beijing": auction()})
        async def detail(name):
            return {"status": "Sold", "buy": 500}
        self.frag.detail = detail
        await self.scanner.enrich_new()
        self.assertEqual(self.db.get_name("beijing")["buy"], 0)

    def test_invalid_preload_state_has_clear_failure(self):
        self.scanner._set_pstate(round=-1)
        with self.assertRaisesRegex(ValueError, "preload state"):
            self.scanner._pstate()

    async def test_empty_enumeration_is_not_blocked(self):
        self.assertEqual(await self.scanner.enumerate_chunk([]), {})

    async def test_concurrency_setting_is_applied_at_next_operation(self):
        applied = []
        self.frag.configure_concurrency = applied.append
        self.db.set_setting("preload_concurrency", 8)
        await self.scanner.fast_scan()
        self.assertEqual(applied, [8])

    async def test_concurrent_scans_are_serialized(self):
        active = maximum = 0
        async def search(*args, **kwargs):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0.001)
            active -= 1
            return []
        self.frag.search = search
        self.frag.concurrency = 1
        await asyncio.gather(self.scanner.fast_scan(), self.scanner.fast_scan())
        self.assertEqual(maximum, 1)
        self.assertEqual(self.db.conn.execute("SELECT COUNT(*) FROM scans").fetchone()[0], 2)

    def test_reminders_reset_after_auction_deadline_changes(self):
        end = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=45)).isoformat()
        self.seed(auction(end=end))
        self.assertEqual(self.scanner.tick_soon(), 1)
        self.assertEqual(self.scanner.tick_soon(), 0)
        new_end = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=50)).isoformat()
        self.scanner.apply_rows({"beijing": auction(end=new_end)})
        self.assertEqual(self.scanner.tick_soon(), 1)
        self.assertEqual(len(self.events()), 2)

    def test_naive_date_is_ignored_without_crashing_other_reminders(self):
        self.seed(auction(end="2027-01-01T00:00:00"))
        self.assertEqual(self.scanner.tick_soon(), 0)

    def test_batch_prefetch_avoids_per_row_lookup_and_handles_case_duplicates(self):
        self.scanner.apply_rows({"Beijing": auction(price=10)})
        with patch.object(self.db, "get_name", side_effect=AssertionError("per-row lookup")):
            self.scanner.apply_rows({"BEIJING": auction(price=13), "Shanghai": auction("shanghai", 15)})
        self.assertEqual(self.db.conn.execute(
            "SELECT minbid FROM names WHERE name='beijing'").fetchone()["minbid"], 13)
        self.assertEqual(self.db.conn.execute(
            "SELECT status FROM names WHERE name='shanghai'").fetchone()["status"], "On auction")
        self.assertEqual([r["etype"] for r in self.events()], ["new_auction", "bid_up", "new_auction"])

        self.scanner.apply_rows({"beijing": auction(price=13), "BEIJING": auction(price=16)})
        self.assertEqual(self.db.conn.execute(
            "SELECT minbid FROM names WHERE name='beijing'").fetchone()["minbid"], 16)
        self.assertEqual(len([r for r in self.events() if r["etype"] == "bid_up"]), 2)


if __name__ == "__main__":
    unittest.main()
