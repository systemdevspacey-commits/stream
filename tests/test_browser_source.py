import pathlib
import threading
import time
import unittest
from unittest.mock import Mock
from browser_source import BrowserSource


class BrowserSourceTests(unittest.TestCase):
    def source(self):
        source = BrowserSource(Mock(), 'test', pathlib.Path('/tmp/unused'), threading.Event())
        source.sample = Mock(return_value={'frames': 10, 'ready': 4})
        source.open_player = Mock()
        return source

    def test_motion_resets_watchdog(self):
        source = self.source()
        source.last_frame_at = time.monotonic() - 30
        self.assertTrue(source.poll())
        source.open_player.assert_not_called()

    def test_frozen_player_is_reopened(self):
        source = self.source()
        source.frames = 10
        source.last_frame_at = time.monotonic() - 21
        self.assertFalse(source.poll())
        source.open_player.assert_called_once()
        self.assertEqual(source.recoveries, 1)

    def test_recent_stall_does_not_restart(self):
        source = self.source()
        source.frames = 10
        source.last_frame_at = time.monotonic() - 10
        self.assertFalse(source.poll())
        source.open_player.assert_not_called()

    def test_native_player_reset_is_not_a_stall(self):
        source = self.source()
        source.frames = 1000
        source.last_frame_at = time.monotonic() - 21
        self.assertTrue(source.poll())
        self.assertEqual(source.frames, 10)
        source.open_player.assert_not_called()
