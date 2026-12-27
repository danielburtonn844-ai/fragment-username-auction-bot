import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from spb import msg, panels
from spb.db import DB


class MessageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = DB(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_setting('admins', [10])
        self.context = SimpleNamespace(bot_data={'db': self.db}, bot=SimpleNamespace(get_chat=AsyncMock()))

    def update(self, text, uid=10):
        message = SimpleNamespace(text=text, reply_text=AsyncMock())
        return SimpleNamespace(message=message, effective_user=SimpleNamespace(id=uid),
                               effective_chat=SimpleNamespace(type='private'))

    async def test_revoked_admin_cannot_finish_old_input(self):
        panels.set_input_state(self.context, 10, 'set_min')
        self.db.set_setting('admins', [])
        update = self.update('15')
        await msg.on_private_text(update, self.context)
        self.assertEqual(self.db.settings()['min_ton'], 10)
        self.assertIsNone(panels.get_input_state(self.context, 10))

    async def test_inverted_price_range_is_rejected_without_losing_input(self):
        panels.set_input_state(self.context, 10, 'set_min')
        update = self.update('101')
        await msg.on_private_text(update, self.context)
        self.assertEqual(self.db.settings()['min_ton'], 10)
        self.assertEqual(panels.get_input_state(self.context, 10), 'set_min')
        self.assertIn('最低价不能高于最高价', update.message.reply_text.await_args.args[0])
        update.message.text = '50'
        await msg.on_private_text(update, self.context)
        self.assertEqual(self.db.settings()['min_ton'], 50)
        self.assertIsNone(panels.get_input_state(self.context, 10))

    async def test_mixed_valid_invalid_schedule_is_rejected_atomically(self):
        panels.set_input_state(self.context, 10, 'rk_time')
        update = self.update('09:00,invalid,21:00')
        await msg.on_private_text(update, self.context)
        self.assertEqual(self.db.settings()['rank_times'], ['09:00', '21:00'])
        self.assertEqual(panels.get_input_state(self.context, 10), 'rk_time')

    async def test_schedule_is_normalized_and_deduplicated(self):
        panels.set_input_state(self.context, 10, 'rk_time')
        await msg.on_private_text(self.update('21:00，9:00 09:00'), self.context)
        self.assertEqual(self.db.settings()['rank_times'], ['09:00', '21:00'])
        self.assertIsNone(panels.get_input_state(self.context, 10))

    async def test_chat_is_resolved_to_numeric_id_before_saving(self):
        panels.set_input_state(self.context, 10, 'add_target_b')
        self.context.bot.get_chat.return_value = SimpleNamespace(id=-100123, title='Readable name', username='channel_name', type='channel')
        await msg.on_private_text(self.update('@channel_name'), self.context)
        row = self.db.targets()[0]
        self.assertEqual(row['chat_id'], '-100123')
        self.assertEqual(row['title'], 'Readable name')

    async def test_private_user_is_not_accepted_as_channel_target(self):
        panels.set_input_state(self.context, 10, 'add_force_join')
        self.context.bot.get_chat.return_value = SimpleNamespace(id=123, title=None, username='someone', type='private')
        await msg.on_private_text(self.update('@someone'), self.context)
        self.assertEqual(len(self.db.force_join_list()), 0)
        self.assertEqual(panels.get_input_state(self.context, 10), 'add_force_join')

    def test_expired_state_is_removed(self):
        with patch('spb.panels.time.monotonic', return_value=1):
            panels.set_input_state(self.context, 10, 'set_min')
        with patch('spb.panels.time.monotonic', return_value=602):
            self.assertIsNone(panels.get_input_state(self.context, 10))

    def test_chat_reference_rejects_malformed_values(self):
        for value in ('@bad<value>', '--100', '0', '@x', '@' + 'a' * 64):
            self.assertEqual(msg._extract_chat_ref(SimpleNamespace(text=value)), ('', '', ''))
