"""Exercise real PTB polling startup/shutdown with an entirely offline transport."""
import asyncio
import json
import logging
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from telegram.ext import Application
from telegram.request import BaseRequest

import main
from spb.db import DB


class OfflineRequest(BaseRequest):
    def __init__(self):
        self.methods = []
        self.closed = False

    @property
    def read_timeout(self):
        return 1

    async def initialize(self):
        pass

    async def shutdown(self):
        self.closed = True

    async def do_request(self, url, method, request_data=None, **kwargs):
        endpoint = url.rsplit('/', 1)[-1]
        self.methods.append(endpoint)
        if endpoint == 'getMe':
            result = {'id': 123456, 'is_bot': True, 'first_name': 'Offline', 'username': 'offline_test_bot'}
        elif endpoint == 'getUpdates':
            await asyncio.sleep(0.01)
            result = []
        elif endpoint in {'setMyCommands', 'deleteWebhook'}:
            result = True
        else:
            raise AssertionError('unexpected Telegram method: ' + endpoint)
        return 200, json.dumps({'ok': True, 'result': result}).encode()


class OfflineJobs:
    def __init__(self, *args):
        pass

    async def run(self):
        await asyncio.sleep(0.08)
        raise RuntimeError('simulated worker failure')


class PTBLifecycleTests(unittest.TestCase):
    def test_real_polling_cleans_up_after_worker_failure_without_network(self):
        with tempfile.TemporaryDirectory() as folder:
            db = DB(Path(folder) / 'bot.db')
            transport, poll = OfflineRequest(), OfflineRequest()
            builder = Application.builder().token('123456:OFFLINE_TEST_TOKEN').request(transport).get_updates_request(poll)
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                with (patch.object(main.config, 'BOT_TOKEN', '123456:OFFLINE_TEST_TOKEN'),
                      patch.object(main, 'DB', return_value=db),
                      patch.object(main.Application, 'builder', return_value=builder),
                      patch.object(main.Fragment, 'start', new_callable=AsyncMock),
                      patch.object(main, 'Jobs', OfflineJobs),
                      self.assertLogs('main', logging.CRITICAL)):
                    with self.assertRaisesRegex(RuntimeError, 'background worker failed'):
                        main.run_bot(logging.getLogger('test_boot'))
                self.assertIn('getMe', transport.methods)
                self.assertIn('getUpdates', poll.methods)
                self.assertTrue(transport.closed)
                self.assertTrue(poll.closed)
                self.assertTrue(loop.is_closed())
                with self.assertRaises(sqlite3.ProgrammingError):
                    db.conn.execute('SELECT 1')
            finally:
                if not loop.is_closed():
                    loop.close()
                asyncio.set_event_loop(None)
                db.close()
