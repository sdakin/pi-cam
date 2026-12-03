"""Milestone 2 Picamera2 diagnostic and simulated lifecycle checks."""

import argparse
import signal
import unittest
from collections.abc import Callable
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp
from time import sleep
from typing import TYPE_CHECKING
from unittest.mock import MagicMock, Mock, call

from camera_controller import CameraController
from capture_format import CaptureFormat
from config import NATIVE_SIZE, CameraConfig

if TYPE_CHECKING:
    from libcamera import controls
    from picamera2 import Picamera2


def capture_pair(
    camera: "Picamera2",
    continuous_af: "controls.AfModeEnum",
    output_dir: Path,
    wait: Callable[[float], bool],
) -> None:
    """Configure the opened camera and capture two frames in one session."""
    if camera.sensor_resolution != NATIVE_SIZE:
        raise RuntimeError(f"Expected native size {NATIVE_SIZE}, got {camera.sensor_resolution}")

    settings = {"AfMode": continuous_af, "AeEnable": True, "AwbEnable": True}
    missing = settings.keys() - camera.camera_controls.keys()
    if missing:
        raise RuntimeError(f"Camera lacks required controls: {', '.join(sorted(missing))}")

    config = camera.create_still_configuration(
        main={"size": NATIVE_SIZE}, controls=settings, queue=False
    )
    camera.configure(config)
    active_config = camera.camera_configuration()
    if active_config["main"]["size"] != NATIVE_SIZE:
        raise RuntimeError(f"Unexpected stream size: {active_config['main']['size']}")
    print(f"Main stream {NATIVE_SIZE}, sensor configuration {active_config.get('sensor')}", flush=True)
    camera.options["quality"] = 95

    camera.start(show_preview=False)
    for subject, delay in (("near", 2.0), ("far", 5.0)):
        print(f"Aim at the {subject} subject. Capturing in {delay:g} seconds.", flush=True)
        if not wait(delay):
            return
        final_path = output_dir / f"{subject}.jpg"
        with TemporaryDirectory(dir=output_dir) as scratch:
            temporary_path = Path(scratch) / final_path.name
            metadata = camera.capture_file(str(temporary_path))
            temporary_path.replace(final_path)
        print(
            f"Saved {final_path} "
            f"(AfState={metadata.get('AfState')}, LensPosition={metadata.get('LensPosition')})",
            flush=True,
        )


def run_on_pi(camera_number: int | None) -> int:
    from libcamera import controls
    from picamera2 import Picamera2

    cameras = Picamera2.global_camera_info()
    if not cameras:
        raise RuntimeError("No cameras detected")
    for info in cameras:
        print(f"Camera {info['Num']}: {info['Model']} ({info['Id']})", flush=True)
    if camera_number is None:
        if len(cameras) != 1:
            raise RuntimeError("Multiple cameras detected. Select the CAM0 camera with --camera.")
        camera_number = cameras[0]["Num"]
    if camera_number not in {info["Num"] for info in cameras}:
        raise RuntimeError(f"Camera number {camera_number} was not detected")

    stop_signal = None

    def request_stop(signum, _frame):
        nonlocal stop_signal
        stop_signal = signum

    def wait(seconds: float) -> bool:
        if stop_signal is None:
            sleep(seconds)
        return stop_signal is None

    previous_sigint = signal.signal(signal.SIGINT, request_stop)
    previous_sigterm = signal.signal(signal.SIGTERM, request_stop)
    try:
        capture_root = Path(__file__).resolve().parents[1] / "captures"
        capture_root.mkdir(exist_ok=True)
        output_dir = Path(mkdtemp(prefix="camera-diagnostic-", dir=capture_root))
        # Picamera2's context manager stops the stream and closes the camera.
        with Picamera2(camera_number) as camera:
            capture_pair(camera, controls.AfModeEnum.Continuous, output_dir, wait)
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        signal.signal(signal.SIGINT, previous_sigint)
    return 0 if stop_signal is None else 128 + stop_signal


class CameraDiagnosticTests(unittest.TestCase):
    def test_configures_once_and_captures_two_files_while_running(self):
        camera = Mock()
        camera.sensor_resolution = NATIVE_SIZE
        camera.camera_controls = dict.fromkeys(("AfMode", "AeEnable", "AwbEnable"))
        camera.camera_configuration.return_value = {"main": {"size": NATIVE_SIZE}}
        camera.options = {}
        continuous_af = object()

        def save_photo(path: str) -> dict:
            camera.start.assert_called_once_with(show_preview=False)
            Path(path).write_bytes(b"fake photo")
            return {}

        camera.capture_file.side_effect = save_photo
        wait = Mock(return_value=True)
        with TemporaryDirectory() as directory, redirect_stdout(StringIO()):
            output_dir = Path(directory)
            capture_pair(camera, continuous_af, output_dir, wait)
            self.assertEqual(
                sorted(path.name for path in output_dir.iterdir()), ["far.jpg", "near.jpg"]
            )

        camera.create_still_configuration.assert_called_once_with(
            main={"size": NATIVE_SIZE},
            controls={"AfMode": continuous_af, "AeEnable": True, "AwbEnable": True},
            queue=False,
        )
        camera.configure.assert_called_once_with(camera.create_still_configuration.return_value)
        self.assertEqual(camera.options["quality"], 95)
        self.assertEqual(camera.capture_file.call_count, 2)


class CameraControllerTests(unittest.TestCase):
    def setUp(self):
        self.camera = Mock()
        self.camera.sensor_resolution = NATIVE_SIZE
        self.camera.camera_controls = dict.fromkeys(("AfMode", "AeEnable", "AwbEnable"))
        self.camera.camera_configuration.return_value = {
            "main": {"size": NATIVE_SIZE},
            "raw": {"size": NATIVE_SIZE, "format": "SBGGR16"},
        }
        self.camera.options = {}
        self.continuous_af = object()
        self.open_camera = Mock(return_value=(self.camera, self.continuous_af))
        self.wait = Mock()
        settings = CameraConfig(2, NATIVE_SIZE, 2.0, True, True, 95)
        self.controller = CameraController(
            settings, open_camera=self.open_camera, wait=self.wait
        )
        self.addCleanup(self.controller.close)

    def test_captures_twice_in_one_session(self):
        self.controller.start()
        self.controller.capture(Path("first.tmp"))
        self.controller.capture(Path("second.tmp"))
        self.controller.close()
        self.controller.close()

        self.open_camera.assert_called_once_with(2)
        self.camera.create_still_configuration.assert_called_once_with(
            main={"size": NATIVE_SIZE},
            raw={"size": NATIVE_SIZE, "format": "SBGGR10"},
            controls={"AfMode": self.continuous_af, "AeEnable": True, "AwbEnable": True},
            queue=False,
        )
        self.assertEqual(self.camera.options["quality"], 95)
        self.wait.assert_called_once_with(2.0)
        self.camera.assert_has_calls(
            [
                call.start(show_preview=False),
                call.capture_file("first.tmp", format="jpeg"),
                call.capture_file("second.tmp", format="jpeg"),
                call.close(),
            ]
        )
        self.camera.close.assert_called_once_with()
        with self.assertRaisesRegex(RuntimeError, "not started"):
            self.controller.capture(Path("closed.tmp"))

    def test_raw_request_released_after_write_failure(self):
        context = self.camera.captured_request.return_value = MagicMock()
        request = context.__enter__.return_value
        request.save_dng.side_effect = [None, OSError("disk full")]
        self.controller.start()
        self.assertIs(
            self.controller.capture(Path("frame.tmp"), CaptureFormat.RAW),
            request.get_metadata.return_value,
        )
        with self.assertRaisesRegex(OSError, "disk full"):
            self.controller.capture(Path("frame.tmp"), CaptureFormat.RAW)
        request.save_dng.assert_has_calls([call("frame.tmp"), call("frame.tmp")])
        self.assertEqual(context.__exit__.call_count, 2)
        self.camera.start.assert_called_once()

    def test_standby_restarts_same_configuration_and_reapplies_controls(self):
        self.controller.start()
        self.controller.enter_standby()
        with self.assertRaisesRegex(RuntimeError, "Standby"):
            self.controller.capture(Path("asleep.tmp"))
        with self.assertRaisesRegex(RuntimeError, "not streaming"):
            self.controller.meter()
        self.controller.wake()
        self.assertIs(self.controller.meter(), self.camera.capture_metadata.return_value)
        self.controller.capture(Path("awake.tmp"))
        self.controller.close()

        self.open_camera.assert_called_once_with(2)
        self.camera.configure.assert_called_once()
        self.assertEqual(self.wait.call_args_list, [call(2.0), call(2.0)])
        self.camera.assert_has_calls([
            call.start(show_preview=False),
            call.stop(),
            call.set_controls({"AfMode": self.continuous_af, "AeEnable": True, "AwbEnable": True}),
            call.start(show_preview=False),
            call.capture_metadata(),
            call.capture_file("awake.tmp", format="jpeg"),
            call.close(),
        ])

    def test_closes_camera_when_warmup_fails_and_can_retry(self):
        self.wait.side_effect = RuntimeError("warmup failed")
        with self.assertRaisesRegex(RuntimeError, "warmup failed"):
            self.controller.start()
        self.camera.close.assert_called_once_with()
        with self.assertRaisesRegex(RuntimeError, "not started"):
            self.controller.capture(Path("closed.tmp"))

        self.wait.side_effect = None
        self.controller.start()
        self.assertEqual(self.open_camera.call_count, 2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true", required=True)
    parser.add_argument("--camera", type=int, help="camera number shown in the diagnostic listing")
    args = parser.parse_args()
    try:
        exit_code = run_on_pi(args.camera)
    except (ImportError, OSError, RuntimeError) as error:
        parser.exit(1, f"Camera diagnostic failed: {error}\n")
    raise SystemExit(exit_code)
