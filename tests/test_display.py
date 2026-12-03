"""PiOLED status and worker tests without I²C hardware."""

import unittest
from contextlib import contextmanager
from pathlib import Path
from queue import Queue
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import Mock, patch

from capture_format import CaptureFormat
from display_controller import DisplayController, status_rows


class DisplayTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)

    def test_counts_images_and_estimates_for_selected_format(self):
        for name in ("one.JPG", "two.dng", "three.jpeg", ".capture-1.tmp", ".hidden.dng"):
            (self.output / name).touch()
        (self.output / "directory.jpg").mkdir()
        (self.output / "link.jpg").symlink_to(self.output / "one.JPG")
        with patch("display_controller.disk_usage", return_value=Mock(free=50_000_000)):
            self.assertEqual(
                status_rows(self.output, "Ready", CaptureFormat.RAW),
                ("Ready", "Format  RAW", "Saved   3", "Left    ~2"),
            )
            self.assertEqual(
                status_rows(self.output, "Saving", CaptureFormat.JPG),
                ("Saving", "Format  JPG", "Saved   3", "Left    ~20"),
            )

    def test_worker_refreshes_and_releases_display(self):
        frames = Queue()
        closed = Event()

        @contextmanager
        def open_display():
            try:
                yield frames.put
            finally:
                closed.set()

        display = DisplayController(self.output, open_display=open_display)
        with patch("display_controller.disk_usage", return_value=Mock(free=50_000_000)):
            display.start(CaptureFormat.RAW)
            self.addCleanup(display.close)
            self.assertEqual(frames.get(timeout=5), ("Starting", "", "Photos 0 [2]", ""))
            (self.output / "frame.jpg").touch()
            display.update("Standby", CaptureFormat.RAW)
            self.assertEqual(frames.get(timeout=5), ("", "Standby", "", ""))
            display.update("Waking up...", CaptureFormat.RAW)
            self.assertEqual(frames.get(timeout=5), ("", "Waking up...", "", ""))
            display.update("Ready", CaptureFormat.JPG)
            self.assertEqual(frames.get(timeout=5), ("Ready", "", "Photos 1 [20]", "JPG"))
            display.update("Ready", CaptureFormat.RAW, "1/125  ISO 240")
            self.assertEqual(
                frames.get(timeout=5), ("Ready", "1/125  ISO 240", "Photos 1 [2]", "RAW"),
            )
            display.update("Saving", CaptureFormat.RAW, "1/125  ISO 240")
            self.assertEqual(
                frames.get(timeout=5), ("Saving", "1/125  ISO 240", "Photos 1 [2]", ""),
            )
            display.close()
        self.assertTrue(closed.is_set())

    def test_missing_display_is_logged(self):
        display = DisplayController(
            self.output, open_display=Mock(side_effect=OSError("I²C device missing"))
        )
        with self.assertLogs("display_controller", level="ERROR") as logs:
            display.start(CaptureFormat.RAW)
            display.close()
        self.assertIn("I²C device missing", logs.output[0])
