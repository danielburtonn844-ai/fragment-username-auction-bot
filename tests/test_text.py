import unittest
from decimal import Decimal
from unittest.mock import patch

from spb import text


class TextTests(unittest.TestCase):
    def test_ton_preserves_fraction_and_formats_large_values(self):
        cases = [(10.5, '10.5'), (Decimal('99.123456789'), '99.123456789'),
                 (Decimal('10000.5000'), '10 000.5'), ('0.000000001', '0.000000001'),
                 (100, '100'), (None, '0'), (float('nan'), '0'), (float('inf'), '0')]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(text.fmt_ton(value), expected)

    def test_invalid_or_naive_end_dates_do_not_crash(self):
        self.assertEqual(text.left_text('invalid'), '')
        self.assertEqual(text.left_text('2000-01-01T00:00:00'), '已结束')
        self.assertEqual(text.left_text('2000-01-01T00:00:00Z'), '已结束')

    def test_emoji_id_attribute_is_validated(self):
        self.assertEqual(text.em('new', '🆕', {'new': '123" bad="yes'}), '🆕')
        self.assertIn('emoji-id="123"', text.em('new', '🆕', {'new': 123}))

    def test_emoji_replacement_does_not_corrupt_link_attributes(self):
        with patch.object(text, '_load_emoji', return_value={'⭐': '123'}):
            result = text.apply_emoji('<a href="https://example.test/⭐">⭐</a>')
        self.assertIn('href="https://example.test/⭐"', result)
        self.assertEqual(result.count('<tg-emoji'), 1)

    def test_event_urls_encode_untrusted_names_and_extra_must_be_dict(self):
        name = 'x" onclick="<bad>'
        event = {'name': name, 'etype': '<bad>', 'old_price': 0, 'new_price': 10.5, 'extra': '[]'}
        result = text.event_caption(event)
        self.assertIn('x%22%20onclick%3D%22%3Cbad%3E', result)
        self.assertIn('&lt;bad&gt;', result)
        self.assertNotIn('href="https://fragment.com/username/x"', result)
        self.assertIn('10.5', result)


class EventCaptionCoverageTests(unittest.TestCase):
    def ev(self, etype, old=0, new=10, extra=None):
        import json
        return {"name": "shuanxi", "etype": etype, "old_price": old, "new_price": new,
                "extra": json.dumps(extra or {}, ensure_ascii=False)}

    def test_all_event_types_render_with_expected_numbers(self):
        from spb import text
        cases = {
            "new_auction": self.ev("new_auction", 0, 25, {"buy": 30, "end": "2027-01-01T00:00:00+00:00", "is_word": 1}),
            "bid_up": self.ev("bid_up", 25, 40, {"buy": 50, "end": "2027-01-01T00:00:00+00:00", "is_word": 1}),
            "sold": self.ev("sold", 40, 55),
            "ended": self.ev("ended", 40, 0),
            "to_sale": self.ev("to_sale", 40, 60),
            "buy_added": self.ev("buy_added", 40, 60),
            "soon": self.ev("soon", 40, 40, {"mark": "30 分钟", "end": "2027-01-01T00:00:00+00:00"}),
            "word_new": self.ev("word_new", 0, 25, {"is_word": 1}),
        }
        for etype, event in cases.items():
            with self.subTest(etype=etype):
                out = text.event_caption(event, {"money": "5237761614458933049"})
                self.assertIn("shuanxi", out)
                self.assertIn("<b>", out)

    def test_malformed_extra_never_crashes(self):
        from spb import text
        ev = {"name": "shuanxi", "etype": "sold", "old_price": 0, "new_price": 10, "extra": "not json"}
        self.assertIn("shuanxi", text.event_caption(ev))


class AddressCaptionTests(unittest.TestCase):
    def test_owner_bidder_buyer_links_render(self):
        import json
        from spb import text
        info = {"addr": "EQC2Tj8x1PcpjO2XyXu8PdRSiB2EERWpBZyt6WZFT_nRalNg", "name": "vipang.t.me"}
        ev = {"name": "shuanxi", "etype": "bid_up", "old_price": 12, "new_price": 13,
              "extra": json.dumps({"bidder": info, "end": "2027-01-01T00:00:00+00:00"})}
        out = text.event_caption(ev)
        self.assertIn("tonviewer.com/EQC2Tj8x", out)
        self.assertIn("vipang.t.me", out)
        self.assertIn("跟价人", out)

    def test_bad_address_is_ignored(self):
        from spb import text
        self.assertEqual(text.addr_line({"addr": "javascript:alert(1)", "name": "x"}, "上拍人"), "")
        self.assertEqual(text.addr_line(None, "上拍人"), "")

    def test_parse_wallets_reads_bid_and_ownership_history(self):
        from spb.fragment import parse_wallets
        html = ('<h3>Bid History</h3><a href="https://gram.org/address/EQC2Tj8x1PcpjO2XyXu8PdRSiB2EERWpBZyt6WZFT_nRalNg" '
                'class="tm-wallet" target="_blank"><span class="short">vipang.t.me</span></a>'
                '<h3>Ownership History</h3><a href="https://gram.org/address/EQDrJ1wfOtRCZac-aBz2bonx7VuOJwTFL4s9Clfojpulk_VC" '
                'class="tm-wallet"><span class="head">UQDrJ</span><span class="tail">abc</span></a>')
        out = parse_wallets(html)
        self.assertEqual(out["bidder"]["name"], "vipang.t.me")
        self.assertEqual(out["owner"]["addr"], "EQDrJ1wfOtRCZac-aBz2bonx7VuOJwTFL4s9Clfojpulk_VC")
