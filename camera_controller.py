"""Persistent Picamera2 lifecycle and still capture."""

import logging
from collections.abc import Callable
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from typing import TYPE_CHECKING, Any

from capture_format import CaptureFormat
from config import CameraConfig

if TYPE_CHECKING:
    from libcamera import controls
    from picamera2 import Picamera2

logger = logging.getLogger(__name__)


def _open_camera(index: int) -> "tuple[Picamera2, controls.AfModeEnum]":
    from libcamera import controls
    from picamera2 import Picamera2

    cameras = Picamera2.global_camera_info()
    for camera in cameras:
        logger.info("Camera %s: %s (%s)", camera["Num"], camera.get("Model"), camera["Id"])
    if not cameras:
        raise RuntimeError("No cameras detected")
    if index not in {camera["Num"] for camera in cameras}:
        raise RuntimeError(f"Configured camera index {index} was not detected")
    continuous = controls.AfModeEnum.Continuous
    return Picamera2(index), continuous


class CameraController:
    """Own one camera session and serialize hardware operations."""

    def __init__(
        self,
        config: CameraConfig,
        *,
        open_camera: "Callable[[int], tuple[Picamera2, controls.AfModeEnum]]" = _open_camera,
        wait: Callable[[float], None] = sleep,
    ):
        self._config = config
        self._open_camera = open_camera
        self._wait = wait
        self._lock = Lock()
        self._camera: Picamera2 | None = None
        self._streaming = False
        self._controls: dict[str, Any] = {}

    def start(self) -> None:
        """Open, configure, start and warm up the camera."""
        with self._lock:
            if self._camera is not None:
                raise RuntimeError("Camera is already started")

            camera, continuous = self._open_camera(self._config.index)
            try:
                settings = self._configure(camera, continuous)
                camera.start(show_preview=False)
                self._wait(self._config.warmup_seconds)
            except BaseException:
                camera.close()
                raise
            self._camera = camera
            self._controls = settings
            self._streaming = True

    def _configure(
        self, camera: "Picamera2", continuous: "controls.AfModeEnum"
    ) -> dict[str, Any]:
        if camera.sensor_resolution != self._config.size:
            raise RuntimeError(
                f"Expected native resolution {self._config.size}, got {camera.sensor_resolution}"
            )
        settings = {
            "AfMode": continuous,
            "AeEnable": self._config.auto_exposure,
            "AwbEnable": self._config.auto_white_balance,
        }
        missing = settings.keys() - camera.camera_controls.keys()
        if missing:
            raise RuntimeError(f"Camera lacks required controls: {', '.join(sorted(missing))}")

        configuration = camera.create_still_configuration(
            main={"size": self._config.size},
            raw={"size": self._config.size, "format": "SBGGR10"},
            controls=settings,
            queue=False,
        )
        camera.configure(configuration)
        active = camera.camera_configuration()
        size = active["main"]["size"]
        if size != self._config.size:
            raise RuntimeError(f"Expected stream size {self._config.size}, got {size}")
        raw = active.get("raw")
        if not raw or raw["size"] != self._config.size or "_" in raw["format"]:
            raise RuntimeError(f"Expected a full-resolution unpacked RAW stream, got {raw}")
        logger.info(
            "Camera stream size %s, RAW format %s, sensor configuration %s",
            size, raw["format"], active.get("sensor"),
        )
        camera.options["quality"] = self._config.jpeg_quality
        return settings

    def enter_standby(self) -> None:
        """Stop the stream while retaining the configured session."""
        with self._lock:
            if self._camera is None or not self._streaming:
                raise RuntimeError("Camera is not streaming")
            self._camera.stop()
            self._streaming = False

    def wake(self) -> tuple[float, float]:
        """Restart the configured stream and return restart and warmup seconds."""
        with self._lock:
            if self._camera is None or self._streaming:
                raise RuntimeError("Camera is not in Standby")
            started = monotonic()
            self._camera.set_controls(self._controls)
            self._camera.start(show_preview=False)
            streaming = monotonic()
            self._wait(self._config.warmup_seconds)
            self._streaming = True
            return streaming - started, monotonic() - streaming

    def capture(
        self, path: Path, capture_format: CaptureFormat = CaptureFormat.JPG
    ) -> dict[str, Any]:
        """Write the selected format and return frame metadata."""
        with self._lock:
            if self._camera is None:
                raise RuntimeError("Camera is not started")
            if not self._streaming:
                raise RuntimeError("Camera is in Standby")
            if capture_format is CaptureFormat.RAW:
                with self._camera.captured_request() as request:
                    request.save_dng(str(path))
                    return request.get_metadata()
            return self._camera.capture_file(str(path), format="jpeg")

    def meter(self) -> dict[str, Any]:
        """Read a streaming frame's metadata without saving its image."""
        with self._lock:
            if self._camera is None or not self._streaming:
                raise RuntimeError("Camera is not streaming")
            return self._camera.capture_metadata()

    def close(self) -> None:
        """Wait for any capture to finish, then stop and release the camera."""
        with self._lock:
            if self._camera is not None:
                # Picamera2.close() stops the stream before releasing the camera.
                self._camera.close()
                self._camera = None
                self._streaming = False
