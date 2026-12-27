"""离线验证按目标投递、重启恢复、降级及并发限流。"""
import asyncio
import datetime
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram.error import Forbidden, RetryAfter, TelegramError

from spb.db import DB
from spb.notify import Broadcaster, _event_priority


class DeliveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.temp.name) / 'test.db')
        self.bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=1)),
                                   send_photo=AsyncMock(return_value=SimpleNamespace(message_id=2)))
        self.bc = Broadcaster(SimpleNamespace(bot=self.bot), self.db)
        self.bc._rate_wait = AsyncMock()
        self.render = patch('spb.notify.poster.render', return_value=None)
        self.render.start()
        self.caption = patch('spb.notify.T.event_caption', return_value='caption')
        self.caption.start()

    def tearDown(self):
        self.caption.stop()
        self.render.stop()
        self.db.close()
        self.temp.cleanup()

    def event(self, name='nihao'):
        self.db.add_event(name, 'new_auction', 0, 10, {'is_word': 1})
        self.db.commit()
        return self.db.conn.execute('SELECT * FROM events WHERE name=? ORDER BY id DESC', (name,)).fetchone()

    def target(self, cid):
        self.db.add_target(cid, cid, 'broadcast', 1)

    def soon_event(self, event_end=None, current_end=None, status='On auction'):
        extra = {'mark_key': '10m', 'mark': '10分钟'}
        if event_end is not None:
            extra['end'] = event_end
        if current_end is not None:
            self.db.upsert_name('nihao', status, 10, 0, current_end, 1, '', '')
        self.db.add_event('nihao', 'soon', 10, 10, extra)
        self.db.commit()
        return self.db.conn.execute("SELECT * FROM events WHERE etype='soon' ORDER BY id DESC").fetchone()

    async def test_expired_soon_is_archived_with_audit(self):
        self.target('A')
        past = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=1)).isoformat()
        ev = self.soon_event(past, past)
        await self.bc.deliver_pending()
        self.bot.send_message.assert_not_awaited()
        self.assertFalse(self.db.pending_events())
        audit = self.db.conn.execute('SELECT * FROM audit').fetchone()
        self.assertIn(str(ev['id']), audit['detail'])
        self.assertEqual(audit['action'], '过期提醒')

    async def test_postponed_soon_preserves_already_successful_target(self):
        self.target('A')
        self.target('B')
        end = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=10)
        ev = self.soon_event(end.isoformat(), (end + datetime.timedelta(hours=1)).isoformat())
        self.bc._ensure_deliveries(ev['id'], ['A', 'B'])
        self.db.conn.execute("UPDATE event_deliveries SET state='sent',message_id=9 WHERE chat_id='A'")
        self.db.commit()
        await self.bc.deliver_pending()
        self.bot.send_message.assert_not_awaited()
        states = {r['chat_id']: r['state'] for r in self.db.conn.execute('SELECT * FROM event_deliveries')}
        self.assertEqual(states, {'A': 'sent', 'B': 'expired'})

    async def test_sold_soon_is_not_delivered(self):
        self.target('A')
        future = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=10)).isoformat()
        self.soon_event(future, future, status='Sold')
        await self.bc.deliver_pending()
        self.bot.send_message.assert_not_awaited()
        self.assertFalse(self.db.pending_events())

    async def test_legacy_soon_uses_current_deadline(self):
        self.target('A')
        past = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(minutes=1)).isoformat()
        self.soon_event(current_end=past)
        await self.bc.deliver_pending()
        self.bot.send_message.assert_not_awaited()
        self.assertFalse(self.db.pending_events())

    async def test_unknown_soon_deadline_is_not_discarded(self):
        self.target('A')
        self.soon_event('bad time', '')
        await self.bc.deliver_pending()
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.db.conn.execute('SELECT COUNT(*) FROM audit').fetchone()[0], 0)

    async def test_expiry_is_rechecked_after_rate_wait(self):
        self.target('A')
        future = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=10)).isoformat()
        self.soon_event(current_end=future)
        async def rate_wait(chat_id):
            self.db.conn.execute("UPDATE names SET status='Sold'")
            self.db.commit()
        self.bc._rate_wait.side_effect = rate_wait
        await self.bc.deliver_pending()
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(self.db.conn.execute('SELECT state FROM event_deliveries').fetchone()[0], 'expired')

    async def test_non_reminder_is_not_expired_by_current_status(self):
        self.target('A')
        self.db.upsert_name('nihao', 'Sold', 0, 0, '', 1, '', '')
        self.event()
        await self.bc.deliver_pending()
        self.bot.send_message.assert_awaited_once()

    async def test_no_targets_keeps_event_pending(self):
        ev = self.event()
        self.assertFalse(await self.bc.deliver_pending())
        self.assertEqual(self.db.pending_events()[0]['id'], ev['id'])
        self.assertEqual(self.bot.send_message.await_count, 0)

    async def test_partial_failure_retries_only_failed_target_after_restart(self):
        self.target('A')
        self.target('B')
        self.event()

        async def send(**kwargs):
            if kwargs['chat_id'] == 'B':
                raise TelegramError('network unavailable')
            return SimpleNamespace(message_id=3)
        self.bot.send_message.side_effect = send
        self.assertTrue(await self.bc.deliver_pending())
        self.assertEqual(len(self.db.pending_events()), 1)
        states = {r['chat_id']: r for r in self.db.conn.execute('SELECT * FROM event_deliveries')}
        self.assertEqual(states['A']['state'], 'sent')
        self.assertEqual(states['B']['state'], 'pending')
        self.assertGreater(states['B']['next_attempt'], 0)
        self.assertFalse(await self.bc.deliver_pending())
        self.bot.send_message.reset_mock(side_effect=True)
        self.bot.send_message.return_value = SimpleNamespace(message_id=4)
        restarted = Broadcaster(SimpleNamespace(bot=self.bot), self.db)
        restarted._rate_wait = AsyncMock()
        self.db.conn.execute('UPDATE event_deliveries SET next_attempt=0')
        self.db.commit()
        await restarted.deliver_pending()
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.assertEqual(self.bot.send_message.call_args.kwargs['chat_id'], 'B')
        self.assertEqual(len(self.db.pending_events()), 0)

    async def test_success_log_recovers_interrupted_delivery_state(self):
        self.target('A')
        ev = self.event()
        self.db.log_broadcast('A', ev['id'], 99, 1)
        await self.bc.deliver_pending()
        self.bot.send_message.assert_not_awaited()
        row = self.db.conn.execute('SELECT * FROM event_deliveries').fetchone()
        self.assertEqual(row['state'], 'sent')
        self.assertEqual(row['message_id'], 99)
        self.assertEqual(len(self.db.pending_events()), 0)

    async def test_completed_deliveries_finalize_event_after_restart(self):
        self.target('A')
        ev = self.event()
        self.bc._ensure_deliveries(ev['id'], ['A'])
        self.db.conn.execute("UPDATE event_deliveries SET state='sent'")
        self.db.commit()
        await self.bc.deliver_pending()
        self.bot.send_message.assert_not_awaited()
        self.assertEqual(len(self.db.pending_events()), 0)

    async def test_failed_backlog_does_not_starve_new_events(self):
        self.target('A')
        for i in range(125):
            ev = self.event('old' + str(i))
            self.db.conn.execute('INSERT INTO event_deliveries(event_id,chat_id,next_attempt) VALUES(?,?,?)',
                                 (ev['id'], 'A', 99999999999))
        ev = self.event('fresh')
        await self.bc.deliver_pending()
        self.bot.send_message.assert_awaited_once()
        self.assertEqual(self.db.conn.execute('SELECT sent FROM events WHERE id=?', (ev['id'],)).fetchone()['sent'], 1)

    async def test_disabled_snapshot_target_does_not_block_new_events(self):
        self.target('A')
        ev = self.event('old')
        self.bc._ensure_deliveries(ev['id'], ['A'])
        self.db.toggle_target('A')
        self.target('B')
        self.event('fresh')
        await self.bc.deliver_pending()
        self.assertEqual(self.bot.send_message.await_count, 1)
        self.assertEqual(self.bot.send_message.call_args.kwargs['chat_id'], 'B')
        self.assertEqual([r['id'] for r in self.db.pending_events()], [ev['id']])

    async def test_forbidden_target_keeps_pending_but_other_target_succeeds(self):
        self.target('A')
        self.target('B')
        self.event()
        async def send(**kwargs):
            if kwargs['chat_id'] == 'A':
                raise Forbidden('not enough rights')
            return SimpleNamespace(message_id=1)
        self.bot.send_message.side_effect = send
        with patch('spb.config.ADMIN_ID', 0):
            await self.bc.deliver_pending()
        records = {r['chat_id']: r for r in self.db.conn.execute('SELECT * FROM event_deliveries')}
        self.assertEqual(records['A']['state'], 'pending')
        self.assertGreater(records['A']['next_attempt'], records['A']['updated_at'] + 3599)
        self.assertEqual(records['B']['state'], 'sent')

    async def test_custom_emoji_fallback_also_removes_button_icon(self):
        ev = self.event()
        self.caption.stop()
        self.caption = patch('spb.notify.T.event_caption', return_value='<tg-emoji emoji-id="1">X</tg-emoji>')
        self.caption.start()
        self.bot.send_message.side_effect = [TelegramError('custom emoji invalid'), SimpleNamespace(message_id=1)]
        self.assertTrue(await self.bc.send_event('A', ev))
        self.assertFalse(self.db.settings()['use_custom_emoji'])
        self.assertEqual(self.bc._rate_wait.await_count, 2)
        calls = self.bot.send_message.call_args_list
        self.assertIn('<tg-emoji', calls[0].kwargs['text'])
        self.assertNotIn('<tg-emoji', calls[1].kwargs['text'])
        self.assertNotIn('icon_custom_emoji_id', calls[1].kwargs['reply_markup'].to_dict()['inline_keyboard'][0][0])

    async def test_unrelated_entity_error_does_not_disable_emoji(self):
        self.bot.send_message.side_effect = TelegramError("Can't parse entities")
        self.assertFalse(await self.bc.send_event('A', self.event()))
        self.assertTrue(self.db.settings()['use_custom_emoji'])
        self.assertEqual(self.bot.send_message.await_count, 1)

    async def test_retry_after_timedelta_is_deferred_not_dropped(self):
        self.target('A')
        self.event()
        self.bot.send_message.side_effect = RetryAfter(datetime.timedelta(seconds=12))
        await self.bc.deliver_pending()
        row = self.db.conn.execute('SELECT * FROM event_deliveries').fetchone()
        self.assertEqual(row['state'], 'pending')
        self.assertGreaterEqual(row['next_attempt'] - row['updated_at'], 13)

    def test_priority_parses_json_instead_of_matching_whitespace(self):
        ev = {'extra': json.dumps({'is_word': 1}, separators=(',', ':')), 'new_price': 10, 'id': 1}
        self.assertFalse(_event_priority(ev)[0])


class RateTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_callers_obey_shared_spacing_and_chat_limit(self):
        bc = Broadcaster(SimpleNamespace(bot=None), None)
        clock = [0.0]
        original_sleep = asyncio.sleep
        async def sleep(seconds):
            clock[0] += seconds
            await original_sleep(0)
        with patch('spb.notify.time', SimpleNamespace(monotonic=lambda: clock[0])), patch('spb.notify.asyncio.sleep', side_effect=sleep):
            await asyncio.gather(*(bc._rate_wait('A') for _ in range(21)))
        self.assertGreaterEqual(bc._chat_times['A'][-1], 60)
        self.assertLessEqual(len(bc._chat_times['A']), 20)
        self.assertTrue(all(b - a >= 2 for a, b in zip(bc._global_times, bc._global_times[1:], strict=False)))
