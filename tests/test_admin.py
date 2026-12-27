"""管理后台新功能离线回归：用户/封禁、管理员、日志、备份、强制关注增强。"""
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram.error import BadRequest

from spb import backup, cmd, force_join, msg, panels, text as T, ui
from spb.db import DB
from spb.pagination import clamp_page, parse_page
from spb.ui import grid


class AdminTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.db = DB(':memory:')
        self.addCleanup(self.db.close)
        self.db.set_setting('admins', [10])
        self.context = SimpleNamespace(
            bot_data={'db': self.db},
            bot=SimpleNamespace(
                id=999,
                get_chat_member=AsyncMock(return_value=SimpleNamespace(status='member')),
                get_chat=AsyncMock(),
                send_photo=AsyncMock(),
                send_message=AsyncMock(),
                send_document=AsyncMock(),
            ),
        )
        force_join.invalidate()

    def query(self, data, uid=10, chat_type='private', username=''):
        message = SimpleNamespace(
            chat=SimpleNamespace(id=uid, type=chat_type),
            reply_text=AsyncMock(), delete=AsyncMock())
        q = SimpleNamespace(
            data=data, from_user=SimpleNamespace(id=uid, username=username), message=message,
            answer=AsyncMock(), edit_message_text=AsyncMock())
        return q, SimpleNamespace(callback_query=q)

    def text_update(self, text, uid=10, username=''):
        message = SimpleNamespace(text=text, reply_text=AsyncMock())
        return SimpleNamespace(
            message=message,
            effective_user=SimpleNamespace(id=uid, username=username),
            effective_chat=SimpleNamespace(type='private'))

    def callbacks(self, q):
        keyboard = q.edit_message_text.await_args.kwargs['reply_markup']
        return [b.callback_data for row in keyboard.inline_keyboard for b in row if b.callback_data]

    # ---------------- 管理首页与用户管理 ----------------
    async def test_admin_home_has_new_entries_and_user_stats(self):
        self.db.touch_user(20, 'alice')
        self.db.touch_user(21, 'bob')
        self.db.set_user_blocked(21, True)
        q, update = self.query('a:h', uid=10)
        await panels.on_callback(update, self.context)
        displayed = q.edit_message_text.await_args.args[0]
        self.assertIn('用户 2', displayed)
        self.assertIn('封禁 1', displayed)
        self.assertIn('强制关注', displayed)
        callbacks = self.callbacks(q)
        for expected in ('a:user', 'a:adm', 'a:logs', 'a:backup', 'a:fj'):
            self.assertIn(expected, callbacks)

    async def test_user_list_pagination_detail_and_ban_toggle(self):
        for i in range(20):
            self.db.touch_user(100 + i, 'user%d' % i)
        q, update = self.query('a:user', uid=10)
        await panels.on_callback(update, self.context)
        displayed = q.edit_message_text.await_args.args[0]
        self.assertIn('共 20 人', displayed)
        self.assertIn('第 1/2 页', displayed)
        callbacks = self.callbacks(q)
        self.assertIn('a:user:p:1', callbacks)
        self.assertIn('a:us', callbacks)
        self.assertTrue(any(c.startswith('a:ud:') for c in callbacks))

        q, update = self.query('a:user:p:999', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIn('第 2/2 页', q.edit_message_text.await_args.args[0])

        q, update = self.query('a:ud:100', uid=10)
        await panels.on_callback(update, self.context)
        detail = q.edit_message_text.await_args.args[0]
        self.assertIn('<code>100</code>', detail)
        self.assertIn('@user0', detail)
        self.assertIn('正常', detail)
        self.assertIn('a:uban:100', self.callbacks(q))

        q, update = self.query('a:uban:100', uid=10)
        await panels.on_callback(update, self.context)
        self.assertTrue(self.db.is_user_blocked(100))
        self.assertIn('已封禁', q.edit_message_text.await_args.args[0])
        audit = self.db.list_audit(1)[0]
        self.assertEqual(audit['action'], '封禁用户')
        self.assertIn('a:uban:100', self.callbacks(q))

        q, update = self.query('a:uban:100', uid=10)
        await panels.on_callback(update, self.context)
        self.assertFalse(self.db.is_user_blocked(100))
        self.assertEqual(self.db.list_audit(1)[0]['action'], '解封用户')
        self.assertIn('✅ 正常', q.edit_message_text.await_args.args[0])

    async def test_cannot_ban_admin_or_missing_user(self):
        self.db.touch_user(10, 'admin')
        q, update = self.query('a:uban:10', uid=10)
        await panels.on_callback(update, self.context)
        self.assertFalse(self.db.is_user_blocked(10))
        self.assertTrue(q.answer.await_args.kwargs['show_alert'])
        self.assertIn('不能封禁管理员', q.answer.await_args.args[0])

        q, update = self.query('a:ud:10', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIn('🛡 管理员', q.edit_message_text.await_args.args[0])
        self.assertNotIn('a:uban:10', self.callbacks(q))

        q, update = self.query('a:uban:9999', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIn('用户不存在', q.edit_message_text.await_args.args[0])

    async def test_non_admin_callback_registers_and_updates_user(self):
        q, update = self.query('m:h', uid=40, username='newbie')
        await panels.on_callback(update, self.context)
        row = self.db.get_user(40)
        self.assertIsNotNone(row)
        self.assertEqual(row['username'], 'newbie')
        self.assertIn('jinianai', q.edit_message_text.await_args.args[0])

    def test_newer_database_schema_is_refused_and_upgrade_sets_version(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'future.db'
            conn = sqlite3.connect(path)
            conn.execute('PRAGMA user_version=99')
            conn.commit()
            conn.close()
            with self.assertRaisesRegex(RuntimeError, 'newer than supported'):
                DB(path)
        self.assertEqual(self.db.conn.execute('PRAGMA user_version').fetchone()[0], 2)

    async def test_banned_user_is_gated_in_start_callback_text_and_help(self):
        self.db.touch_user(20, 'alice')
        self.db.set_user_blocked(20, True)
        upd = self.text_update('/start', uid=20, username='alice')
        await cmd.cmd_start(upd, self.context)
        self.assertIn('限制使用', upd.message.reply_text.await_args.args[0])

        q, update = self.query('m:au:0', uid=20)
        await panels.on_callback(update, self.context)
        self.assertTrue(q.answer.await_args.kwargs['show_alert'])
        self.assertEqual(q.edit_message_text.await_args.args[0], panels.BLOCKED_TEXT)

        upd = self.text_update('hello', uid=20, username='alice')
        await msg.on_private_text(upd, self.context)
        self.assertIn('限制使用', upd.message.reply_text.await_args.args[0])

        upd = self.text_update('/help', uid=20, username='alice')
        await cmd.cmd_help(upd, self.context)
        self.assertIn('限制使用', upd.message.reply_text.await_args.args[0])

        self.db.set_user_blocked(20, False)
        upd = self.text_update('/start', uid=20, username='alice')
        await cmd.cmd_start(upd, self.context)
        self.assertIn('jinianai', upd.message.reply_text.await_args.args[0])

    async def test_admin_bypasses_ban_gate(self):
        self.db.touch_user(10, 'admin')
        self.db.set_user_blocked(10, True)
        q, update = self.query('m:h', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIn('jinianai', q.edit_message_text.await_args.args[0])

    async def test_user_search_flow_escapes_like_wildcards(self):
        self.db.touch_user(123, 'alice')
        self.db.touch_user(456, 'a_b')
        q, update = self.query('a:us', uid=10)
        await panels.on_callback(update, self.context)
        self.assertEqual(panels.get_input_state(self.context, 10), 'user_search')
        self.assertIn('关键词', q.message.reply_text.await_args.args[0])

        upd = self.text_update('_', uid=10)
        await msg.on_private_text(upd, self.context)
        result = upd.message.reply_text.await_args
        self.assertIn('@a_b', result.args[0])
        self.assertNotIn('alice', result.args[0])
        self.assertIsNone(panels.get_input_state(self.context, 10))

        panels.set_input_state(self.context, 10, 'user_search')
        upd = self.text_update('%', uid=10)
        await msg.on_private_text(upd, self.context)
        self.assertIn('未找到', upd.message.reply_text.await_args.args[0])

        panels.set_input_state(self.context, 10, 'user_search')
        upd = self.text_update('alice', uid=10)
        await msg.on_private_text(upd, self.context)
        call = upd.message.reply_text.await_args
        self.assertIn('@alice', call.args[0])
        callbacks = [b.callback_data for row in call.kwargs['reply_markup'].inline_keyboard for b in row]
        self.assertIn('a:ud:123', callbacks)

    async def test_clicking_any_button_clears_pending_input(self):
        panels.set_input_state(self.context, 10, 'set_min')
        q, update = self.query('m:h', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIsNone(panels.get_input_state(self.context, 10))
        panels.set_input_state(self.context, 10, 'set_min')
        q, update = self.query('a:set', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIsNone(panels.get_input_state(self.context, 10))

    # ---------------- 管理员管理 ----------------
    async def test_admin_management_add_remove_and_validation(self):
        self.db.touch_user(77, 'helper')
        with patch('spb.config.ADMIN_ID', 1):
            q, update = self.query('a:adm', uid=10)
            await panels.on_callback(update, self.context)
            self.assertIn('<code>1</code>', q.edit_message_text.await_args.args[0])

            q, update = self.query('a:admadd', uid=10)
            await panels.on_callback(update, self.context)
            self.assertEqual(panels.get_input_state(self.context, 10), 'adm_add')

            upd = self.text_update('abc', uid=10)
            await msg.on_private_text(upd, self.context)
            self.assertIn('数字 Telegram ID', upd.message.reply_text.await_args.args[0])
            self.assertEqual(panels.get_input_state(self.context, 10), 'adm_add')

            upd = self.text_update('0', uid=10)
            await msg.on_private_text(upd, self.context)
            self.assertIn('有效范围', upd.message.reply_text.await_args.args[0])

            upd = self.text_update('1', uid=10)
            await msg.on_private_text(upd, self.context)
            self.assertIn('主管理员', upd.message.reply_text.await_args.args[0])
            self.assertIsNone(panels.get_input_state(self.context, 10))

            panels.set_input_state(self.context, 10, 'adm_add')
            upd = self.text_update('77', uid=10)
            await msg.on_private_text(upd, self.context)
            self.assertEqual(self.db.settings()['admins'], [10, 77])
            self.assertEqual(self.db.list_audit(1)[0]['action'], '添加管理员')

            q, update = self.query('a:h', uid=77)
            await panels.on_callback(update, self.context)
            self.assertIn('管理后台', q.edit_message_text.await_args.args[0])

            q, update = self.query('a:admdel:77', uid=10)
            await panels.on_callback(update, self.context)
            self.assertEqual(self.db.settings()['admins'], [10])
            self.assertEqual(self.db.list_audit(1)[0]['action'], '移除管理员')

            q, update = self.query('a:admdel:1', uid=10)
            await panels.on_callback(update, self.context)
            self.assertTrue(q.answer.await_args.kwargs['show_alert'])
            self.assertIn('主管理员不可移除', q.answer.await_args.args[0])

            q, update = self.query('a:admdel:88', uid=10)
            await panels.on_callback(update, self.context)
            self.assertIn('不在管理员列表', q.answer.await_args.args[0])

    # ---------------- 操作日志 ----------------
    async def test_audit_log_page_and_admin_mutations_are_recorded(self):
        self.db.add_target('-1001', 'Target', 'broadcast', 10)
        for data in ('a:set:iv:15', 'a:set:pc:8', 'a:set:bf', 'a:set:bd:7',
                     'a:set:sn', 'a:rk:e', 'a:tg:t:-1001', 'a:fj:e'):
            q, update = self.query(data, uid=10)
            await panels.on_callback(update, self.context)
        actions = {r['action'] for r in self.db.list_audit(50)}
        for expected in ('设置扫描间隔', '设置并发', '切换补漏扫描', '设置补漏周期',
                         '切换快结束提醒', '切换榜单', '切换目标', '切换强制关注'):
            self.assertIn(expected, actions)

        for i in range(18):
            self.db.audit(10, '批量操作', '<bad> detail %d' % i)
        q, update = self.query('a:logs', uid=10)
        await panels.on_callback(update, self.context)
        displayed = q.edit_message_text.await_args.args[0]
        self.assertIn('操作日志', displayed)
        self.assertIn('&lt;bad&gt;', displayed)
        self.assertNotIn('<bad>', displayed)

        q, update = self.query('a:logs:p:2', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIn('第 3/3 页', q.edit_message_text.await_args.args[0])

    # ---------------- 强制关注 ----------------
    async def test_force_join_page_enhancements_and_permission_check(self):
        self.db.add_force_join('-1001', '<Chan>', 'chan_user', 'https://t.me/+abc')
        q, update = self.query('a:fj', uid=10)
        await panels.on_callback(update, self.context)
        displayed = q.edit_message_text.await_args.args[0]
        self.assertIn('&lt;Chan&gt;', displayed)
        self.assertIn('@chan_user', displayed)
        self.assertIn('邀请链接已保存', displayed)
        self.assertIn('a:fj:t', self.callbacks(q))

        self.context.bot.get_chat_member.return_value = SimpleNamespace(status='administrator')
        q, update = self.query('a:fj:t', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIn('机器人是管理员', q.edit_message_text.await_args.args[0])
        self.assertEqual(self.context.bot.get_chat_member.await_args.args, ('-1001', 999))

        self.context.bot.get_chat_member.return_value = SimpleNamespace(status='left')
        q, update = self.query('a:fj:t', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIn('不在频道', q.edit_message_text.await_args.args[0])

        self.context.bot.get_chat_member.side_effect = RuntimeError('forbidden')
        q, update = self.query('a:fj:t', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIn('检测失败：RuntimeError', q.edit_message_text.await_args.args[0])

        self.db.del_force_join('-1001')
        q, update = self.query('a:fj:t', uid=10)
        await panels.on_callback(update, self.context)
        self.assertIn('还没有配置强制关注频道', q.edit_message_text.await_args.args[0])

    async def test_force_join_add_stores_invite_link_for_gate(self):
        panels.set_input_state(self.context, 10, 'add_force_join')
        self.context.bot.get_chat.return_value = SimpleNamespace(
            id=-1005, title='Private <Chan>', username='priv_chan', type='channel',
            invite_link='https://t.me/+secret')
        update = self.text_update('@priv_chan', uid=10)
        await msg.on_private_text(update, self.context)
        row = self.db.force_join_list()[0]
        self.assertEqual(row['chat_id'], '-1005')
        self.assertEqual(row['invite_link'], 'https://t.me/+secret')
        self.assertEqual(self.db.list_audit(1)[0]['action'], '加强制关注')
        self.assertIsNone(panels.get_input_state(self.context, 10))

        force_join.invalidate()
        self.context.bot.get_chat_member.return_value = SimpleNamespace(status='left')
        ok, miss = await force_join.check(self.context.bot, self.db, 30)
        self.assertFalse(ok)
        gate, keyboard = force_join.gate_text(miss, self.db)
        self.assertIn('&lt;Chan&gt;', gate)
        self.assertEqual(keyboard.inline_keyboard[0][0].url, 'https://t.me/+secret')

    # ---------------- 数据备份 ----------------
    async def test_backup_button_creates_verified_file_and_sends_document(self):
        with tempfile.TemporaryDirectory() as folder, patch('spb.config.BACKUPS', Path(folder)):
            self.db.touch_user(20, 'alice')
            q, update = self.query('a:backup', uid=10)
            await panels.on_callback(update, self.context)
            files = sorted(Path(folder).glob('bot-*.db'))
            self.assertEqual(len(files), 1)
            with sqlite3.connect(files[0]) as saved:
                self.assertEqual(saved.execute('SELECT username FROM users WHERE user_id=20').fetchone()[0], 'alice')
                self.assertEqual(saved.execute('PRAGMA quick_check').fetchone()[0], 'ok')
            self.context.bot.send_document.assert_awaited_once()
            reply = q.message.reply_text.await_args
            self.assertIn('备份完成', reply.args[0])
            self.assertIn(files[0].name, reply.args[0])
            self.assertEqual(self.db.list_audit(1)[0]['action'], '数据备份')

            q2, update = self.query('a:backup', uid=10)
            await panels.on_callback(update, self.context)
            self.assertEqual(len(list(Path(folder).glob('bot-*.db'))), 2)

    async def test_backup_failure_is_reported_and_audited(self):
        with patch('spb.backup.create', side_effect=RuntimeError('disk full')):
            q, update = self.query('a:backup', uid=10)
            await panels.on_callback(update, self.context)
        self.assertIn('备份失败', q.message.reply_text.await_args.args[0])
        self.assertEqual(self.db.list_audit(1)[0]['action'], '数据备份失败')

    async def test_backup_upload_failure_still_saves_file_and_reports(self):
        self.context.bot.send_document.side_effect = RuntimeError('too big')
        with tempfile.TemporaryDirectory() as folder, patch('spb.config.BACKUPS', Path(folder)):
            q, update = self.query('a:backup', uid=10)
            await panels.on_callback(update, self.context)
            self.assertEqual(len(list(Path(folder).glob('bot-*.db'))), 1)
            reply = q.message.reply_text.await_args
            self.assertIn('备份完成', reply.args[0])
            self.assertIn('上传失败', reply.args[0])
            self.assertEqual(self.db.list_audit(1)[0]['action'], '数据备份')

    def test_backup_prune_only_rotates_managed_snapshots(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            for day in range(1, 10):
                path = directory / ('bot-2026010%d-000000.db' % day)
                path.write_bytes(b'x')
                os.utime(path, (1_700_000_000 + day, 1_700_000_000 + day))
            keep_other = directory / 'bot-before-upgrade.db'
            keep_other.write_bytes(b'x')
            plain = directory / 'notes.txt'
            plain.write_text('keep')
            removed = backup.prune(directory, keep=7)
            self.assertEqual(len(removed), 2)
            left = sorted(p.name for p in directory.glob('bot-*.db'))
            self.assertNotIn('bot-20260101-000000.db', left)
            self.assertNotIn('bot-20260102-000000.db', left)
            self.assertIn('bot-before-upgrade.db', left)
            self.assertTrue(plain.exists())

    # ---------------- 命令与工具 ----------------
    async def test_help_text_and_help_handler_registration(self):
        update = self.text_update('/help', uid=30)
        await cmd.cmd_help(update, self.context)
        reply = update.message.reply_text.await_args
        self.assertIn('帮助', reply.args[0])
        self.assertIn('/start', reply.args[0])

        import main
        with patch.object(main.config, 'BOT_TOKEN', '123456:OFFLINE_TEST_TOKEN'):
            app = main.build_application(self.db)
        commands = set()
        for handler in app.handlers[0]:
            commands |= set(getattr(handler, 'commands', ()))
        self.assertTrue({'start', 'help', 'admin'} <= commands)

    async def test_edit_falls_back_to_plain_text_and_answer_swallows_old_query(self):
        q = SimpleNamespace(edit_message_text=AsyncMock(side_effect=[BadRequest("Can't parse entities"), None]))
        await ui.edit_text(q, '<b>hello</b> &amp; bye')
        calls = q.edit_message_text.call_args_list
        self.assertEqual(calls[0].args[0], '<b>hello</b> &amp; bye')
        self.assertEqual(calls[0].kwargs['parse_mode'], 'HTML')
        self.assertEqual(calls[1].args[0], 'hello & bye')
        self.assertEqual(calls[1].kwargs.get('reply_markup'), None)

        q = SimpleNamespace(edit_message_text=AsyncMock(side_effect=BadRequest('Message is not modified')))
        await ui.edit_text(q, 'same')
        self.assertEqual(q.edit_message_text.await_count, 1)

        q = SimpleNamespace(answer=AsyncMock(side_effect=BadRequest('Query is too old')))
        await ui.answer(q, 'old', alert=True)

    def test_pagination_and_text_helpers(self):
        self.assertEqual(parse_page('bad'), 0)
        self.assertEqual(parse_page(-5), 0)
        self.assertEqual(parse_page(2**40), 0)
        self.assertEqual(clamp_page(9, 25, 20), (1, 2))
        self.assertEqual(clamp_page(1, 0, 20), (0, 1))
        self.assertEqual(grid([1, 2, 3, 4], 3), [[1, 2, 3], [4]])
        self.assertEqual(T.plain('<b>a</b> &amp; <i>b</i>'), 'a & b')


if __name__ == '__main__':
    unittest.main()
