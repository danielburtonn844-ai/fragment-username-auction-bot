import asyncio
import time
import unittest

import httpx

from spb.fragment import Blocked, Fragment, amount, parse_rows


def row(name="beijing", price="12.5", status=""):
    return ("<tr data-extra='x' class='other tm-row-selectable'><td>"
            f"<a href='/username/{name}'>name</a>"
            f"<span class='icon-ton amount'><b>{price}</b></span>"
            f"{status}</td></tr>")


class ParserTests(unittest.TestCase):
    def test_first_and_only_row_is_retained(self):
        rows = parse_rows("<table>" + row() + "</table>", "On auction")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "beijing")
        self.assertEqual(rows[0]["price"], 12.5)
        self.assertEqual(rows[0]["status"], "On auction")

    def test_rows_attributes_entities_and_status(self):
        status = "<span class='extra tm-status-unavail'> For <b>sale</b> </span>"
        rows = parse_rows(row("BEIJING", "1,200", status) + row("shanghai", "99"))
        self.assertEqual([r["name"] for r in rows], ["beijing", "shanghai"])
        self.assertEqual(rows[0]["status"], "For sale")
        self.assertEqual(rows[0]["price"], 1200)

    def test_empty_search_is_allowed_but_unrecognized_markup_is_not(self):
        self.assertEqual(parse_rows("<div>No results</div>"), [])
        with self.assertRaises(ValueError):
            parse_rows("<div><a href='/username/beijing'>unexpected</a></div>")

    def test_bad_price_cannot_become_zero(self):
        for price in ("nan", "-2", "abc"):
            with self.subTest(price=price), self.assertRaises(ValueError):
                parse_rows(row(price=price), "On auction")
        with self.assertRaises(ValueError):
            parse_rows("<tr class='tm-row-selectable'><a href='/username/beijing'>x</a></tr>", "On auction")

    def test_amount_preserves_fraction_and_rejects_invalid_values(self):
        self.assertEqual(amount("10.75"), 10.75)
        self.assertIsInstance(amount("10.0"), int)
        for invalid in ("NaN", "Infinity", "-1", "1e100"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                amount(invalid)


class ClientTests(unittest.IsolatedAsyncioTestCase):
    def make_client(self, handler, **kwargs):
        client = Fragment(request_interval=0, detail_interval=0, **kwargs)
        client.client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        client.hash = "cached"
        self.addAsyncCleanup(client.close)
        return client

    async def test_search_uses_mock_transport(self):
        def handler(request):
            self.assertEqual(request.method, "POST")
            self.assertIn(b"query=beijing", request.content)
            return httpx.Response(200, json={"ok": True, "html": row()})
        client = self.make_client(handler)
        result = await client.search("beijing", "auction")
        self.assertEqual(result[0]["price"], 12.5)
        self.assertEqual(client.requests, 1)

    async def test_rate_limit_opens_shared_cooldown(self):
        calls = []
        def handler(request):
            calls.append(request)
            return httpx.Response(429)
        client = self.make_client(handler)
        with self.assertRaises(Blocked):
            await client.search("beijing")
        with self.assertRaises(Blocked):
            await client.search("shanghai")
        self.assertEqual(len(calls), 1)

    async def test_array_response_is_not_empty_search(self):
        client = self.make_client(lambda request: httpx.Response(200, json=[]))
        with self.assertRaises(Blocked):
            await client.search("beijing")

    async def test_redirect_is_not_followed_as_success(self):
        client = self.make_client(lambda request: httpx.Response(302, headers={"Location": "/"}))
        with self.assertRaises(Blocked):
            await client.search("beijing")

    async def test_invalid_html_response_is_blocked(self):
        client = self.make_client(lambda request: httpx.Response(200, json={"ok": True, "html": ["oops"]}))
        with self.assertRaises(Blocked):
            await client.search("beijing")

    async def test_concurrent_stale_hash_refresh_happens_once(self):
        old_posts = 0
        refreshes = 0
        ready = asyncio.Event()
        async def handler(request):
            nonlocal old_posts, refreshes
            if request.method == "GET":
                refreshes += 1
                return httpx.Response(200, text="api?hash=fresh123")
            if request.url.params["hash"] == "cached":
                old_posts += 1
                if old_posts == 2:
                    ready.set()
                await ready.wait()
                return httpx.Response(200, json={"ok": False, "error": "Bad request"})
            return httpx.Response(200, json={"ok": True, "html": row()})
        client = self.make_client(handler)
        results = await asyncio.gather(client.search("beijing"), client.search("shanghai"))
        self.assertEqual(len(results), 2)
        self.assertEqual(refreshes, 1)

    async def test_global_spacing_applies_to_concurrent_requests(self):
        timestamps = []
        def handler(request):
            timestamps.append(time.monotonic())
            return httpx.Response(200, json={"ok": True, "html": ""})
        client = self.make_client(handler)
        client.request_interval = 0.025
        await asyncio.gather(*(client.search(str(i)) for i in range(4)))
        self.assertTrue(all(b - a >= 0.018 for a, b in zip(timestamps, timestamps[1:], strict=False)))

    async def test_detail_buttons_accept_reordered_attributes_and_decimals(self):
        html = ("<span class='tm-status-unavail'>On auction</span>"
                "<button data-bid-amount='15.25' class='extra js-place-bid-btn'></button>"
                "<button data-bid-amount='50.5' class='js-buy-now-btn extra'></button>"
                "<time datetime='2026-12-26T13:00:00Z'></time>"
                "<span class='tm-status-unavail'>Sold</span>")
        client = self.make_client(lambda request: httpx.Response(200, text=html))
        detail = await client.detail("beijing")
        self.assertEqual(detail, {"status": "On auction", "minbid": 15.25, "buy": 50.5,
                                  "end": "2026-12-26T13:00:00Z"})

    async def test_configured_concurrency_limits_next_batch(self):
        active = maximum = 0
        async def handler(request):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0.002)
            active -= 1
            return httpx.Response(200, json={"ok": True, "html": ""})
        client = self.make_client(handler)
        client.configure_concurrency(3)
        await asyncio.gather(*(client.search(str(index)) for index in range(10)))
        self.assertEqual(maximum, 3)

    async def test_username_cannot_escape_detail_path(self):
        client = self.make_client(lambda request: self.fail("should not request"))
        with self.assertRaises(ValueError):
            await client.detail("../api")


if __name__ == "__main__":
    unittest.main()
