"""Run all regressions with outbound socket connections blocked."""
import os
import socket
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("PTB_TIMEDELTA", "1")


def deny_network(*args, **kwargs):
    raise AssertionError("offline test attempted an outbound socket connection")


if __name__ == "__main__":
    with (patch.object(socket.socket, "connect", deny_network),
          patch.object(socket.socket, "connect_ex", deny_network),
          patch.object(socket, "create_connection", deny_network)):
        suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"))
        outcome = unittest.TextTestRunner(verbosity=2).run(suite)
    raise SystemExit(0 if outcome.wasSuccessful() else 1)
