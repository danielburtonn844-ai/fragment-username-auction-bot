import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from spb import cmd, force_join, panels
from spb.db import DB


class PanelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = DB(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_setting('admins', [10])
        self.context = SimpleNamespace(bot_data={'db': self.db}, bot=SimpleNamespace(
            get_chat_member=AsyncMock(return_value=SimpleNamespace(status='member')),
            send_photo=AsyncMock(), send_message=AsyncMock()))
        force_join.invalidate()

    def query(self, data, uid=20, chat_type='private'):
        message = SimpleNamespace(chat=SimpleNamespace(id=uid, type=chat_type), reply_text=AsyncMock())
        q = SimpleNamespace(data=data, from_user=SimpleNamespace(id=uid), message=message,
                            answer=AsyncMock(), edit_message_text=AsyncMock())
        return q, SimpleNamespace(callback_query=q)

    async def test_user_cannot_open_admin_controls(self):
        q, update = self.query('a:set:iv:5')
        await panels.on_callback(update, self.context)
        self.assertEqual(self.db.settings()['scan_interval'], 30)
        self.assertTrue(q.answer.await_args.kwargs['show_alert'])

    async def test_malformed_callbacks_never_change_settings(self):
        for data in ('a:set:iv:0', 'a:set:pc:-1', 'm:au:not-a-number', 'm:wd:-1', 'm:it:<script>'):
            with self.subTest(data=data):
                q, update = self.query(data, uid=10)
                await panels.on_callback(update, self.context)
                q.edit_message_text.assert_not_awaited()
                self.assertTrue(q.answer.await_args.kwargs['show_alert'])
        self.assertEqual(self.db.settings()['scan_interval'], 30)

    async def test_callbacks_are_private_only(self):
        q, update = self.query('a:set:iv:5', uid=10, chat_type='group')
        await panels.on_callback(update, self.context)
        self.assertEqual(self.db.settings()['scan_interval'], 30)
        q.edit_message_text.assert_not_awaited()

    async def test_old_menu_cannot_bypass_membership_gate(self):
        self.db.add_force_join('-1002', 'Required', 'required_channel')
        self.context.bot.get_chat_member.return_value = SimpleNamespace(status='left')
        q, update = self.query('m:au:0')
        await panels.on_callback(update, self.context)
        self.assertIn('先关注频道', q.edit_message_text.await_args.args[0])

    async def test_join_button_rechecks_without_unregistered_bot_data_hook(self):
        self.db.add_force_join('-1002', 'Required', 'required_channel')
        self.context.bot.get_chat_member.return_value = SimpleNamespace(status='left')
        await force_join.check(self.context.bot, self.db, 20)
        self.context.bot.get_chat_member.return_value = SimpleNamespace(status='member')
        q, update = self.query('m:chk')
        await panels.on_callback(update, self.context)
        self.assertIn('jinianai', q.edit_message_text.await_args.args[0])
        self.assertEqual(self.context.bot.get_chat_member.await_count, 2)

    async def test_stale_pagination_returns_last_valid_page(self):
        self.db.upsert_name('beijing', 'On auction', 10.5, 0, '', 1, 'bei+jing', '北京')
        self.db.commit()
        q, update = self.query('m:au:99999')
        await panels.on_callback(update, self.context)
        self.assertIn('第 1/1 页', q.edit_message_text.await_args.args[0])
        self.assertIn('10.5 TON', q.edit_message_text.await_args.kwargs['reply_markup'].inline_keyboard[0][0].text)

    async def test_command_start_clears_pending_admin_state(self):
        user = SimpleNamespace(id=10, username='admin')
        message = SimpleNamespace(reply_text=AsyncMock())
        update = SimpleNamespace(effective_chat=SimpleNamespace(type='private'), effective_user=user, message=message)
        panels.set_input_state(self.context, 10, 'set_min')
        await cmd.cmd_start(update, self.context)
        self.assertIsNone(panels.get_input_state(self.context, 10))

    def test_dynamic_caption_is_escaped(self):
        caption = panels.item_caption({'name': 'beijing', 'minbid': 10.5, 'buy': 0, 'is_word': 0,
                                       'py': '<bad>&', 'end_at': ''})
        self.assertIn('&lt;bad&gt;&amp;', caption)
        self.assertIn('10.5 TON', caption)

    def test_panel_buttons_use_portable_emoji(self):
        button = panels.btn('🔥 Current', 'm:h')
        self.assertEqual(button.text, '🔥 Current')
        self.assertIsNone(button.icon_custom_emoji_id)

    async def test_large_admin_target_list_is_paged(self):
        for number in range(65):
            self.db.add_target(str(-1000 - number), '<title>' + 'x' * 100, 'broadcast', 10)
        q, update = self.query('a:tg:p:3', uid=10)
        await panels.on_callback(update, self.context)
        displayed = q.edit_message_text.await_args.args[0]
        keyboard = q.edit_message_text.await_args.kwargs['reply_markup']
        self.assertIn('第 4/4 页', displayed)
        self.assertLess(len(displayed), 4096)
        self.assertLess(len(keyboard.inline_keyboard), 24)
        self.assertIn('&lt;title&gt;', displayed)

    async def test_admin_forced_join_list_is_paged_and_stale_page_is_clamped(self):
        for number in range(25):
            self.db.add_force_join(str(-2000 - number), 'title')
        q, update = self.query('a:fj:p:99999', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIn('第 2/2 页', q.edit_message_text.await_args.args[0])

    async def test_target_with_both_roles_has_explicit_label_and_shared_controls(self):
        self.db.add_target('-100123', 'Shared channel', 'broadcast', 10)
        self.db.conn.execute("UPDATE targets SET kind='both' WHERE chat_id='-100123'")
        self.db.commit()
        q, update = self.query('a:tg', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIn('播报+榜单', q.edit_message_text.await_args.args[0])
        keyboard = q.edit_message_text.await_args.kwargs['reply_markup']
        callbacks = [button.callback_data for row in keyboard.inline_keyboard for button in row]
        self.assertIn('a:tg:t:-100123', callbacks)
        self.assertIn('a:tg:d:-100123', callbacks)
        self.assertEqual(len(self.db.targets()), 1)

    async def test_live_mode_buttons_are_accepted(self):
        q, update = self.query('a:set:lv', uid=10)
        await panels.on_callback(update, self.context)
        self.assertFalse(self.db.settings()['live_mode'])
        q, update = self.query('a:set:lv', uid=10)
        await panels.on_callback(update, self.context)
        self.assertTrue(self.db.settings()['live_mode'])
        q, update = self.query('a:set:lg:60', uid=10)
        await panels.on_callback(update, self.context)
        self.assertEqual(self.db.settings()['live_gap'], 60)

    async def test_channel_link_button_is_accepted_and_validated(self):
        q, update = self.query('a:set:ch', uid=10)
        await panels.on_callback(update, self.context)
        self.assertEqual(panels.get_input_state(self.context, 10), 'set_channel')
        self.assertTrue(q.answer.await_args.kwargs.get('show_alert', False) is False)
