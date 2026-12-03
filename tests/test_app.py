"""Integration checks using fake GPIO and camera controllers."""

import errno
import signal
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Thread
from unittest.mock import Mock, call, patch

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
        def save_photo(path, _format):
            path.write_bytes(b"finished jpeg")
            return {}

        self.camera.capture.side_effect = save_photo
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
                ("Ready", CaptureFormat.RAW, ""),
                ("Saving", CaptureFormat.RAW, ""),
                ("Ready", CaptureFormat.RAW, ""),
                ("Ready", CaptureFormat.JPG, ""),
                ("Saving", CaptureFormat.JPG, ""),
                ("Ready", CaptureFormat.JPG, ""),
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
        self.display.update.assert_any_call("Format not saved", CaptureFormat.JPG, "")

    def test_command_line_format_is_restored_on_next_run(self):
        def press_and_stop(shutter, _toggle, _meter):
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
            return {}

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

    def start_standby_app(self):
        standby_shown = Event()

        def update(status, _format, _exposure):
            if status == "Standby":
                standby_shown.set()

        self.display.update.side_effect = update
        self.app = AppController(
            self.button, self.camera, self.output, preference=self.preference,
            display=self.display, standby_seconds=0.1,
        )
        result, press = self.start_app()
        self.assertTrue(standby_shown.wait(timeout=5), "App did not enter Standby")
        return result, press

    def test_format_toggle_stays_in_standby_and_capture_requires_press_after_wake(self):
        waking = Event()
        release = Event()

        def wake():
            waking.set()
            if not release.wait(timeout=5):
                raise TimeoutError("Test did not release wake")
            return 0.125, 2.0

        self.camera.wake.side_effect = wake
        result, press = self.start_standby_app()
        self.addCleanup(release.set)
        self.button.start.call_args.args[1]()
        self.wait_until_ready()
        self.assertEqual(self.preference.load(), CaptureFormat.RAW)
        self.display.update.assert_any_call("Standby", CaptureFormat.RAW, "")
        self.camera.wake.assert_not_called()

        with self.assertLogs("app_controller", level="DEBUG") as logs:
            press()
            self.assertTrue(waking.wait(timeout=5))
            self.display.update.assert_any_call("Waking up...", CaptureFormat.RAW, "")
            self.camera.capture.assert_not_called()
            press()
            self.camera.close.assert_not_called()
            release.set()
            self.wait_until_ready()
            self.display.update.assert_any_call("Ready", CaptureFormat.RAW, "")
            self.camera.capture.assert_not_called()
            self.assertEqual(list(self.output.iterdir()), [])
            press()
            self.app.request_stop()
            result.result(timeout=5)

        self.assertEqual(
            [entry[0] for entry in self.camera.method_calls],
            ["start", "enter_standby", "wake", "capture", "close"],
        )
        self.assertEqual(len(list(self.output.glob("*.dng"))), 1)
        messages = [record.getMessage() for record in logs.records]
        self.assertLess(messages.index("Camera waking up..."), messages.index("Camera ready"))
        self.assertIn(
            "Standby wake: stream restart 125.0 ms, warmup 2000.0 ms, press to ready",
            "\n".join(logs.output),
        )

    def test_failed_wake_releases_camera_without_capture(self):
        self.camera.wake.side_effect = OSError("restart failed")
        result, press = self.start_standby_app()
        press()
        with self.assertRaisesRegex(RuntimeError, "Capture worker failed") as failure:
            result.result(timeout=5)
        self.assertIs(failure.exception.__cause__, self.camera.wake.side_effect)
        self.camera.capture.assert_not_called()
        self.camera.close.assert_called_once()

    def test_meter_reading_is_replaced_by_saved_frame_exposure(self):
        self.camera.meter.return_value = {
            "ExposureTime": 8000, "AnalogueGain": 2, "DigitalGain": 1.2,
        }

        def capture(path, _format):
            path.write_bytes(b"finished jpeg")
            return {"ExposureTime": 66645, "AnalogueGain": 5, "DigitalGain": 1.5}

        self.camera.capture.side_effect = capture
        result, press = self.start_app()
        self.display.update.assert_called_once_with("Ready", CaptureFormat.JPG, "")
        self.button.start.call_args.args[2]()
        self.wait_until_ready()
        self.display.update.assert_called_with("Ready", CaptureFormat.JPG, "1/125  ISO 240")
        self.camera.capture.assert_not_called()
        with self.assertLogs("app_controller", level="DEBUG") as logs:
            press()
            self.wait_until_ready()
        capture_logs = [
            record for record in logs.records
            if record.getMessage().startswith(("Captured exposure:", "Saved "))
        ]
        self.assertEqual(capture_logs[0].levelname, "INFO")
        self.assertEqual(capture_logs[0].getMessage(), "Captured exposure: 1/15  ISO 750")
        self.assertTrue(capture_logs[1].getMessage().startswith("Saved "))
        self.display.update.assert_called_with("Ready", CaptureFormat.JPG, "1/15  ISO 750")
        self.app.request_stop()
        result.result(timeout=5)

    def test_meter_wakes_from_standby_then_reads_without_saving(self):
        self.camera.wake.return_value = (0.1, 2)
        self.camera.meter.return_value = {
            "ExposureTime": 1000000, "AnalogueGain": 4, "DigitalGain": 1,
        }
        result, _ = self.start_standby_app()
        self.button.start.call_args.args[2]()
        self.wait_until_ready()
        self.display.update.assert_any_call("Waking up...", CaptureFormat.JPG, "")
        self.display.update.assert_any_call("Ready", CaptureFormat.JPG, "1  ISO 400")
        self.assertEqual(list(self.output.iterdir()), [])
        self.app.request_stop()
        result.result(timeout=5)
        self.assertEqual(
            [entry[0] for entry in self.camera.method_calls],
            ["start", "enter_standby", "wake", "meter", "close"],
        )

    def test_press_while_stopping_the_stream_is_serviced_after_stop(self):
        stopping = Event()
        release = Event()

        def stop_stream():
            stopping.set()
            if not release.wait(timeout=5):
                raise TimeoutError("Test did not release stream stop")

        self.camera.enter_standby.side_effect = stop_stream
        self.camera.wake.return_value = (0, 0)
        self.app = AppController(
            self.button, self.camera, self.output, preference=self.preference,
            standby_seconds=0.01,
        )
        result, press = self.start_app()
        self.addCleanup(release.set)
        self.assertTrue(stopping.wait(timeout=5))
        press()
        press()
        self.camera.wake.assert_not_called()
        self.app.request_stop()
        release.set()
        result.result(timeout=5)
        self.camera.wake.assert_called_once()
        self.camera.capture.assert_not_called()

    def test_command_line_standby_timeout_overrides_config(self):
        self.settings = Config(
            self.settings.gpio, self.settings.camera, self.output, "INFO", standby_seconds=25,
        )
        args = ["--config", str(self.config_path)]
        with (
            patch("main.load_config", return_value=self.settings),
            patch("main.logging.basicConfig"),
            patch("main.AppController") as app,
        ):
            self.assertEqual(main(args), 0)
            self.assertEqual(main([*args, "--standby-seconds", "0"]), 0)
            self.assertEqual(main([*args, "--standby-seconds", "5.5"]), 0)
        self.assertEqual(
            [entry.kwargs["standby_seconds"] for entry in app.call_args_list], [25, 0, 5.5],
        )

    def test_command_line_warmup_overrides_config(self):
        with (
            patch("main.load_config", return_value=self.settings),
            patch("main.logging.basicConfig"),
            patch("main.AppController"),
            patch("main.CameraController") as camera,
        ):
            self.assertEqual(main([]), 0)
            self.assertEqual(main(["--warmup-seconds", "1.25"]), 0)
            self.assertEqual(main(["--warmup-seconds", "0"]), 0)
        self.assertEqual(
            [entry.args[0].warmup_seconds for entry in camera.call_args_list], [0, 1.25, 0],
        )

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
