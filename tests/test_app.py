"""Integration checks using fake GPIO and camera controllers."""

import errno
import signal
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Thread
from unittest.mock import Mock, patch

from app_controller import AppController
from capture_format import CaptureFormat, FormatPreference
from config import NATIVE_SIZE, CameraConfig, Config, GpioConfig
from main import main


class AppControllerTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name) / "captures"
        self.config_path = self.output.parent / "test.toml"
        self.preference = FormatPreference(self.output.parent / "test.toml.preferences")
        self.preference.save(CaptureFormat.JPG)
        self.settings = Config(
            GpioConfig(17, True, 0.05),
            CameraConfig(0, NATIVE_SIZE, 0, True, True, 95),
            self.output,
            "INFO",
        )
        self.button = Mock()
        self.started = Event()
        self.button.start.side_effect = lambda *_: self.started.set()
        self.camera = Mock()
        self.camera.capture.side_effect = lambda path, _: path.write_bytes(b"finished jpeg")
        self.display = Mock()
        self.app = AppController(
            self.button,
            self.camera,
            self.output,
            preference=self.preference,
            display=self.display,
            now=lambda: datetime(2026, 11, 29, 14, 32, 5),
        )

    def start_app(self):
        result = Future()

        def run():
            try:
                self.app.run()
            except BaseException as error:
                result.set_exception(error)
            else:
                result.set_result(None)

        thread = Thread(target=run, daemon=True)
        thread.start()

        def stop_and_join():
            self.app.request_stop()
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())

        self.addCleanup(stop_and_join)
        self.assertTrue(self.started.wait(timeout=5), "Button did not start")
        return result, self.button.start.call_args.args[0]

    def wait_until_ready(self):
        with self.app._condition:
            self.assertTrue(self.app._condition.wait_for(lambda: self.app._ready, timeout=5))

    def test_startup_logs_display_status_with_oled_disabled(self):
        self.output.mkdir()
        (self.output / "existing.dng").touch()
        self.button.start.side_effect = lambda *_: self.app.request_stop()
        self.app = AppController(
            self.button, self.camera, self.output, preference=self.preference
        )
        with (
            patch("display_controller.disk_usage", return_value=Mock(free=50_000_000)),
            self.assertLogs("app_controller", level="INFO") as logs,
        ):
            self.app.run()
        self.assertEqual(
            [record.getMessage() for record in logs.records[-4:]],
            [f"Ready. Saving captures to {self.output}", "Format  JPG", "Saved   1", "Left    ~20"],
        )

    def test_first_run_raw_and_mode_toggle_saves_jpg(self):
        self.preference.path.unlink()
        result, press = self.start_app()
        press()
        self.wait_until_ready()
        self.button.start.call_args.args[1]()
        self.wait_until_ready()
        self.assertEqual(self.preference.load(), CaptureFormat.JPG)

        press()
        self.app.request_stop()
        result.result(timeout=5)
        self.assertEqual(
            {path.suffix for path in self.output.iterdir()}, {".dng", ".jpg"}
        )
        self.assertEqual(
            [call.args[1] for call in self.camera.capture.call_args_list],
            [CaptureFormat.RAW, CaptureFormat.JPG],
        )
        self.camera.start.assert_called_once()
        self.display.start.assert_called_once_with(CaptureFormat.RAW)
        self.assertEqual(
            [call.args for call in self.display.update.call_args_list],
            [
                ("Ready", CaptureFormat.RAW),
                ("Saving", CaptureFormat.RAW),
                ("Ready", CaptureFormat.RAW),
                ("Ready", CaptureFormat.JPG),
                ("Saving", CaptureFormat.JPG),
                ("Ready", CaptureFormat.JPG),
            ],
        )
        self.display.close.assert_called_once()

    def test_mode_toggle_save_failure_keeps_current_format(self):
        result, press = self.start_app()
        with (
            patch.object(self.preference, "save", side_effect=OSError("disk full")),
            self.assertLogs("app_controller", level="ERROR"),
        ):
            self.button.start.call_args.args[1]()
            self.wait_until_ready()
        press()
        self.app.request_stop()
        result.result(timeout=5)
        self.assertEqual(self.preference.load(), CaptureFormat.JPG)
        self.assertEqual(self.camera.capture.call_args.args[1], CaptureFormat.JPG)
        self.display.update.assert_any_call("Format not saved", CaptureFormat.JPG)

    def test_command_line_format_is_restored_on_next_run(self):
        def press_and_stop(shutter, _toggle):
            shutter()
            signal.raise_signal(signal.SIGTERM)

        self.button.start.side_effect = press_and_stop
        args = ["--config", str(self.config_path)]
        with (
            patch("main.load_config", return_value=self.settings),
            patch("main.logging.basicConfig"),
            patch("main.ButtonController", return_value=self.button),
            patch("main.CameraController", return_value=self.camera),
        ):
            self.assertEqual(main([*args, "--format", "raw"]), 0)
            self.assertEqual(main(args), 0)
            self.assertEqual(main([*args, "--format", "jpg"]), 0)
            self.assertEqual(main(args), 0)
        self.assertEqual(
            [call.args[1] for call in self.camera.capture.call_args_list],
            [CaptureFormat.RAW, CaptureFormat.RAW, CaptureFormat.JPG, CaptureFormat.JPG],
        )

    def test_one_capture_during_concurrent_presses_and_shutdown(self):
        capturing = Event()
        release = Event()

        def capture(path, _):
            path.write_bytes(b"partial")
            capturing.set()
            if not release.wait(timeout=5):
                raise TimeoutError("Test did not release the camera")
            path.write_bytes(b"finished jpeg")

        self.camera.capture.side_effect = capture
        result, press = self.start_app()
        self.addCleanup(release.set)
        barrier = Barrier(8)

        def simultaneous_press(_):
            barrier.wait(timeout=5)
            press()

        with ThreadPoolExecutor(max_workers=8) as callers:
            list(callers.map(simultaneous_press, range(8)))

        self.assertTrue(capturing.wait(timeout=5))
        self.assertEqual(list(self.output.glob("*.jpg")), [])
        press()
        self.app.request_stop()
        press()
        self.camera.close.assert_not_called()
        release.set()
        result.result(timeout=5)

        self.camera.start.assert_called_once_with()
        self.camera.capture.assert_called_once()
        self.camera.close.assert_called_once_with()
        self.button.close.assert_called_once_with()
        photo = self.output / "20261129-143205.jpg"
        self.assertEqual(photo.read_bytes(), b"finished jpeg")
        self.assertEqual(list(self.output.iterdir()), [photo])

    def test_same_second_photos_preserve_existing_files(self):
        result, press = self.start_app()
        existing = self.output / "20261129-143205.jpg"
        existing.write_bytes(b"existing")
        press()
        self.wait_until_ready()
        press()
        self.app.request_stop()
        result.result(timeout=5)

        self.assertEqual(existing.read_bytes(), b"existing")
        self.assertEqual(
            sorted(path.name for path in self.output.iterdir()),
            ["20261129-143205-02.jpg", "20261129-143205-03.jpg", existing.name],
        )
        self.assertEqual(self.camera.capture.call_count, 2)

    def test_storage_error_cleans_staging_file_and_allows_another_press(self):
        result, press = self.start_app()
        with (
            patch.object(self.app, "_publish", side_effect=PermissionError("denied")),
            self.assertLogs("app_controller", level="ERROR") as logs,
        ):
            press()
            self.wait_until_ready()
        self.assertIn("Capture storage error", logs.output[0])
        self.assertEqual(list(self.output.iterdir()), [])

        press()
        self.app.request_stop()
        result.result(timeout=5)
        self.assertEqual([path.name for path in self.output.iterdir()], ["20261129-143205.jpg"])

    def test_debug_latency_starts_when_press_is_accepted(self):
        result, press = self.start_app()
        with (
            patch("app_controller.monotonic", side_effect=[100.0, 100.125, 100.5]),
            self.assertLogs("app_controller", level="DEBUG") as logs,
        ):
            press()
            self.app.request_stop()
            result.result(timeout=5)
        captured = "\n".join(logs.output)
        self.assertIn("in 0.375 seconds", captured)
        self.assertIn("Press to JPEG publication: 500.0 ms", captured)

    def test_disk_full_during_staging_is_recoverable(self):
        result, press = self.start_app()
        with (
            patch(
                "app_controller.NamedTemporaryFile",
                side_effect=OSError(errno.ENOSPC, "No space left on device"),
            ),
            self.assertLogs("app_controller", level="DEBUG") as logs,
        ):
            press()
            self.wait_until_ready()
        captured = "\n".join(logs.output)
        self.assertIn("No space left on device", captured)
        self.assertNotIn("Saved ", captured)
        self.assertNotIn("Press to JPEG publication", captured)
        self.camera.capture.assert_not_called()
        self.assertEqual(list(self.output.iterdir()), [])

        press()
        self.app.request_stop()
        result.result(timeout=5)
        self.camera.capture.assert_called_once()

    def test_camera_write_failure_is_fatal_and_cleans_partial_file(self):
        def fail_after_writing(path, _):
            path.write_bytes(b"partial")
            raise OSError(errno.ENOSPC, "No space left on device")

        self.camera.capture.side_effect = fail_after_writing
        result, press = self.start_app()
        press()
        with self.assertRaisesRegex(RuntimeError, "Capture worker failed") as raised:
            result.result(timeout=5)
        self.assertEqual(raised.exception.__cause__.__cause__.errno, errno.ENOSPC)
        self.assertEqual(list(self.output.iterdir()), [])
        self.button.close.assert_called_once_with()
        self.camera.close.assert_called_once_with()

    def test_invalid_output_fails_before_opening_hardware(self):
        self.output.write_bytes(b"not a directory")
        with self.assertRaises(FileExistsError):
            self.app.run()
        self.camera.start.assert_not_called()
        self.button.start.assert_not_called()

    def test_button_start_failure_releases_camera(self):
        self.button.start.side_effect = RuntimeError("GPIO unavailable")
        with self.assertRaisesRegex(RuntimeError, "GPIO unavailable"):
            self.app.run()
        self.camera.close.assert_called_once_with()
        self.button.close.assert_called_once_with()

    def test_entry_point_reports_camera_start_failure_and_releases_resources(self):
        for failure in (RuntimeError("No cameras detected"), OSError(errno.EBUSY, "Camera busy")):
            with self.subTest(failure=failure):
                self.camera.reset_mock()
                self.camera.start.side_effect = failure
                with (
                    patch("main.load_config", return_value=self.settings),
                    patch("main.logging.basicConfig"),
                    patch("main.ButtonController", return_value=self.button),
                    patch("main.CameraController", return_value=self.camera),
                    self.assertLogs("main", level="ERROR") as logs,
                ):
                    self.assertEqual(main(["--config", str(self.config_path)]), 1)
                self.assertIn(str(failure), logs.output[0])
                self.camera.close.assert_called_once_with()
                self.button.start.assert_not_called()
                self.camera.capture.assert_not_called()
                self.assertEqual(list(self.output.iterdir()), [])

    def test_entry_point_handles_signals_and_restores_handlers(self):
        previous = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
        for sig, handler in previous.items():
            with self.subTest(signal=sig):
                self.button.start.side_effect = lambda *_, signum=sig: signal.raise_signal(signum)
                self.camera.reset_mock()
                self.button.reset_mock()
                with (
                    patch("main.load_config", return_value=self.settings),
                    patch("main.logging.basicConfig"),
                    patch("main.ButtonController", return_value=self.button),
                    patch("main.CameraController", return_value=self.camera),
                    self.assertLogs("app_controller", level="INFO"),
                ):
                    self.assertEqual(main(["--config", str(self.config_path)]), 0)
                self.assertEqual(signal.getsignal(sig), handler)
                self.camera.close.assert_called_once_with()
                self.button.close.assert_called_once_with()
