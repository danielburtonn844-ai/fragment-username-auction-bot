import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from spb import force_join
from spb.db import DB


class ForceJoinTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        force_join.invalidate()
        self.db = DB(':memory:')
        self.addCleanup(self.db.close)
        self.db.add_force_join('-1001', 'Channel <one>', 'channel_one')
        self.bot = SimpleNamespace(get_chat_member=AsyncMock(return_value=SimpleNamespace(status='left')))

    async def test_cached_denial_keeps_missing_channels_and_is_defensive(self):
        ok, miss = await force_join.check(self.bot, self.db, 20)
        self.assertFalse(ok)
        miss[0]['title'] = 'modified'
        again_ok, again_miss = await force_join.check(self.bot, self.db, 20)
        self.assertFalse(again_ok)
        self.assertEqual(again_miss[0]['title'], 'Channel <one>')
        self.bot.get_chat_member.assert_awaited_once()

    async def test_join_recheck_invalidates_user_cache(self):
        await force_join.check(self.bot, self.db, 20)
        self.bot.get_chat_member.return_value = SimpleNamespace(status='member')
        force_join.invalidate(20)
        self.assertEqual(await force_join.check(self.bot, self.db, 20), (True, []))
        self.assertEqual(self.bot.get_chat_member.await_count, 2)

    async def test_configuration_change_does_not_reuse_old_approval(self):
        self.bot.get_chat_member.return_value = SimpleNamespace(status='member')
        self.assertTrue((await force_join.check(self.bot, self.db, 20))[0])
        self.db.add_force_join('-1002', 'Second', 'channel_two')
        self.bot.get_chat_member.return_value = SimpleNamespace(status='left')
        ok, miss = await force_join.check(self.bot, self.db, 20)
        self.assertFalse(ok)
        self.assertEqual(len(miss), 2)

    async def test_restricted_non_member_is_missing(self):
        self.bot.get_chat_member.return_value = SimpleNamespace(status='restricted', is_member=False)
        self.assertFalse((await force_join.check(self.bot, self.db, 20))[0])

    async def test_membership_network_failure_stays_fail_open_but_is_not_cached(self):
        self.bot.get_chat_member.side_effect = [RuntimeError('offline'), SimpleNamespace(status='left')]
        self.assertTrue((await force_join.check(self.bot, self.db, 20))[0])
        self.assertFalse((await force_join.check(self.bot, self.db, 20))[0])

    def test_gate_escapes_titles_and_does_not_emit_unsafe_links(self):
        text, kb = force_join.gate_text([{'title': '<a href="bad">name</a>', 'chat_id': '-1002',
                                          'invite_link': 'javascript:alert(1)'}], self.db)
        self.assertIn('&lt;a href="bad"&gt;', text)
        self.assertEqual(len(kb.inline_keyboard), 1)
        self.assertEqual(kb.inline_keyboard[0][0].callback_data, 'm:chk')
