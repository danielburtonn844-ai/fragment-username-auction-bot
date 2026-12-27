"""定时触发、配置变更及后台取消的离线回归。"""
import asyncio
import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from telegram.error import RetryAfter

from spb.jobs import Jobs, TZ, _next_after, _parse_times
from spb.fragment import Blocked
from spb.db import DB
from spb.scanner import Scanner


class ScheduleTests(unittest.TestCase):
    def test_next_after_crosses_midnight_and_exact_slot(self):
        now = datetime.datetime(2026, 12, 31, 23, 59, 59, tzinfo=TZ)
        self.assertEqual(_next_after(0, 0, now), 1)
        now = datetime.datetime(2026, 12, 31, 9, 0, tzinfo=TZ)
        self.assertEqual(_next_after(9, 0, now), 86400)

    def test_parse_times_rejects_invalid_and_deduplicates(self):
        self.assertEqual(_parse_times(['09:00', '9:00', '24:00', '12:60', 'bad', None, '21:00']), ((9, 0), (21, 0)))


class JobTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bc = SimpleNamespace(_rate_wait=AsyncMock(), defer_retry=lambda e: None)
        self.jobs = Jobs(SimpleNamespace(bot=SimpleNamespace()), None, None, self.bc)

    async def test_wait_retains_due_slot_across_midnight(self):
        clock = [datetime.datetime(2026, 12, 31, 23, 59, 45, tzinfo=TZ)]
        class FakeDateTime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return clock[0]
        async def sleep(seconds):
            clock[0] += datetime.timedelta(seconds=seconds + 0.01)
        with patch('spb.jobs.datetime.datetime', FakeDateTime), patch('spb.jobs.asyncio.sleep', side_effect=sleep):
            slot = await self.jobs._wait_for_slot(lambda: ['00:00'])
        self.assertEqual(slot, datetime.datetime(2027, 1, 1, 0, 0, tzinfo=TZ))

    async def test_schedule_reloads_changed_configuration(self):
        clock = [datetime.datetime(2026, 12, 26, 8, 0, tzinfo=TZ)]
        settings = [['21:00']]
        class FakeDateTime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return clock[0]
        async def sleep(seconds):
            clock[0] += datetime.timedelta(seconds=seconds)
            settings[0] = ['08:01']
        with patch('spb.jobs.datetime.datetime', FakeDateTime), patch('spb.jobs.asyncio.sleep', side_effect=sleep):
            slot = await self.jobs._wait_for_slot(lambda: settings[0])
        self.assertEqual(slot.hour, 8)
        self.assertEqual(slot.minute, 1)

    async def test_job_failure_propagates_and_cancels_siblings(self):
        cancelled = []
        async def fatal():
            await asyncio.sleep(0)
            raise RuntimeError('test failure')
        async def waiting():
            try:
                await asyncio.Future()
            finally:
                cancelled.append(True)
        self.jobs.scan_loop = fatal
        self.jobs.preload_loop = waiting
        self.jobs.backfill_loop = waiting
        self.jobs.rank_loop = waiting
        self.jobs.heartbeat_loop = waiting
        self.jobs.reminder_loop = waiting
        with self.assertRaisesRegex(RuntimeError, 'test failure'):
            await self.jobs.run()
        self.assertEqual(len(cancelled), 5)

    async def test_cancelling_jobs_cleans_up_all_children(self):
        entered = []
        cancelled = []
        async def waiting():
            entered.append(True)
            try:
                await asyncio.Future()
            finally:
                cancelled.append(True)
        for name in ['scan_loop', 'preload_loop', 'backfill_loop', 'rank_loop', 'heartbeat_loop', 'reminder_loop']:
            setattr(self.jobs, name, waiting)
        task = asyncio.create_task(self.jobs.run())
        for _ in range(3):
            await asyncio.sleep(0)
        self.assertEqual(len(entered), 6)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertEqual(len(cancelled), 6)

    async def test_independent_reminder_loop_enqueues_without_fast_scan(self):
        db = DB(':memory:')
        try:
            end = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=9)).isoformat()
            db.upsert_name('nihao', 'On auction', 10, 0, end, 1, '', '')
            db.commit()
            self.jobs.scanner = Scanner(db, SimpleNamespace())
            self.jobs.scanner.fast_scan = AsyncMock()
            self.bc.wake = Mock()
            with patch('spb.jobs.asyncio.sleep', side_effect=asyncio.CancelledError) as sleep:
                with self.assertRaises(asyncio.CancelledError):
                    await self.jobs.reminder_loop()
            self.jobs.scanner.fast_scan.assert_not_awaited()
            events = db.pending_events()
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]['etype'], 'soon')
            self.bc.wake.assert_called_once()
            sleep.assert_called_once_with(30)
        finally:
            db.close()

    async def test_reminder_loop_recovers_errors_and_only_wakes_for_new_events(self):
        self.jobs.scanner = SimpleNamespace(tick_soon=Mock(side_effect=[RuntimeError('temporary'), 0, 1]))
        self.bc.wake = Mock()
        with patch('spb.jobs.asyncio.sleep', side_effect=[None, None, asyncio.CancelledError]) as sleep:
            with self.assertLogs('spb.jobs', level='ERROR'):
                with self.assertRaises(asyncio.CancelledError):
                    await self.jobs.reminder_loop()
        self.assertEqual(self.jobs.scanner.tick_soon.call_count, 3)
        self.bc.wake.assert_called_once()
        self.assertEqual([call.args for call in sleep.call_args_list], [(30,), (30,), (30,)])

    async def test_initial_seed_survives_preload_writes_between_retries(self):
        conn = Mock()
        conn.execute.return_value.fetchone.side_effect = [{'c': 0}, {'c': 9}]
        self.jobs.db = SimpleNamespace(conn=conn, settings=lambda: {'scan_interval': 1})
        self.jobs.scanner = SimpleNamespace(fail_count=1, state={},
            fast_scan=AsyncMock(side_effect=[Blocked('blocked'), 0]),
            enrich_new=AsyncMock(), tick_soon=Mock())
        self.bc.wake = Mock()
        waits = []
        async def sleep(seconds):
            waits.append(seconds)
            if len(waits) > 1:
                raise asyncio.CancelledError
        with patch('spb.jobs.asyncio.sleep', side_effect=sleep):
            with self.assertRaises(asyncio.CancelledError):
                await self.jobs.scan_loop()
        self.assertEqual(self.jobs.scanner.fast_scan.await_count, 2)
        self.assertTrue(all(call.kwargs['seed'] for call in self.jobs.scanner.fast_scan.call_args_list))
        self.assertEqual(conn.execute.call_count, 1)

    async def test_scan_backoff_does_not_double_increment_scanner_failure(self):
        self.jobs.db = SimpleNamespace(conn=Mock())
        self.jobs.db.conn.execute.return_value.fetchone.return_value = {'c': 1}
        self.jobs.scanner = SimpleNamespace(fail_count=1, state={}, fast_scan=AsyncMock(side_effect=Blocked('blocked')))
        with patch('spb.jobs.asyncio.sleep', side_effect=asyncio.CancelledError) as sleep:
            with self.assertRaises(asyncio.CancelledError):
                await self.jobs.scan_loop()
        self.assertEqual(self.jobs.scanner.fail_count, 1)
        sleep.assert_called_once_with(120)

    async def test_rank_header_and_pin_share_rate_limiter(self):
        self.jobs.db = SimpleNamespace(targets=Mock(return_value=[{'chat_id': 'A'}]))
        self.jobs.bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=5)),
                                        pin_chat_message=AsyncMock())
        with patch('spb.jobs.q_ranks', return_value=([], [])):
            await self.jobs.send_ranks()
        self.assertEqual(self.bc._rate_wait.await_count, 2)
        self.jobs.bot.send_message.assert_awaited_once()
        self.jobs.bot.pin_chat_message.assert_awaited_once()

    async def test_one_day_backfill_stops_after_wrap_to_zero(self):
        self.jobs.db = SimpleNamespace(settings=lambda: {'backfill_enabled': True, 'backfill_days': 1})
        state = {'idx': 0, 'round': 1, 'seeded': 1}
        requested = []
        async def preload_step(size):
            requested.append(size)
            state.update(idx=0, round=2)
            return {'done': True}
        self.jobs.scanner = SimpleNamespace(_pstate=lambda: dict(state), preload_step=preload_step)
        self.bc.wake = Mock()
        with patch('spb.jobs.subset57', return_value=['a', 'b', 'c', 'd']):
            await self.jobs.backfill_once()
        self.assertEqual(requested, [4])
        self.bc.wake.assert_called_once()

    async def test_backfill_normalizes_legacy_completed_cursor(self):
        self.jobs.db = SimpleNamespace(settings=lambda: {'backfill_enabled': True, 'backfill_days': 2})
        state = {'idx': 4, 'round': 1, 'seeded': 1}
        requested = []
        async def preload_step(size):
            requested.append(size)
            if state['idx'] == 4:
                state.update(idx=0, round=2)
                return {'done': True}
            state['idx'] += size
            return {'done': False}
        self.jobs.scanner = SimpleNamespace(_pstate=lambda: dict(state), preload_step=preload_step)
        self.bc.wake = Mock()
        with patch('spb.jobs.subset57', return_value=['a', 'b', 'c', 'd']):
            await self.jobs.backfill_once()
        self.assertEqual(requested, [1, 2])
        self.assertEqual(state['idx'], 2)

    async def test_rank_retry_after_passes_through_shared_rate_limiter(self):
        retry = RetryAfter(1)
        method = AsyncMock(side_effect=[retry, 'ok'])
        self.bc.defer_retry = Mock()
        self.assertEqual(await self.jobs._send(method, 'A', 'body'), 'ok')
        self.assertEqual(self.bc._rate_wait.await_count, 2)
        self.bc.defer_retry.assert_called_once_with(retry)
