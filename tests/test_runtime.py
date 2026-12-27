import asyncio
import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import main
from spb.runtime import InstanceLock


class RuntimeTests(unittest.TestCase):
    def test_single_instance_lock_is_released(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "bot.lock"
            with InstanceLock(path):
                with self.assertRaises(RuntimeError):
                    with InstanceLock(path):
                        self.fail("lock was not held")
            with InstanceLock(path):
                pass

    def test_log_redaction_covers_message_and_traceback(self):
        with patch.object(main.config, "BOT_TOKEN", "123:secret"):
            record = logging.LogRecord("test", logging.ERROR, "", 0,
                                       "request %s bot123456:ABC_secret", ("123:secret",), None)
            formatted = main.RedactingFormatter("%(message)s").format(record)
        self.assertNotIn("secret", formatted)
        self.assertIn("REDACTED", formatted)

    def test_invalid_environment_is_rejected(self):
        with patch.object(main.config, "BOT_TOKEN", ""), self.assertRaises(ValueError):
            main.config.validate_environment()
        with patch.object(main.config, "BOT_TOKEN", "test"), patch.object(main.config, "ADMIN_ID", 0):
            with self.assertRaises(ValueError):
                main.config.validate_environment()


class LifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_unexpected_worker_exit_requests_nonzero_shutdown(self):
        async def completed():
            return None

        task = asyncio.create_task(completed(), name="test_worker")
        await task
        calls = []
        application = SimpleNamespace(bot_data={"background_tasks": {task}}, stop_running=lambda: calls.append(True))
        main._background_done(application, task)
        self.assertTrue(calls)
        self.assertIsInstance(application.bot_data["background_error"], RuntimeError)

    async def test_shutdown_cancels_all_owned_workers(self):
        stopped = asyncio.Event()

        async def worker():
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        task = asyncio.create_task(worker())
        await asyncio.sleep(0)
        application = SimpleNamespace(bot_data={"background_tasks": {task}})
        await asyncio.wait_for(main.post_stop(application), 1)
        self.assertTrue(task.cancelled())
        self.assertTrue(stopped.is_set())
        self.assertFalse(application.bot_data["background_tasks"])
