"""Persistent Picamera2 lifecycle and still capture."""

import logging
from collections.abc import Callable
from pathlib import Path
from threading import Lock
from time import sleep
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

    def start(self) -> None:
        """Open, configure, start and warm up the camera."""
        with self._lock:
            if self._camera is not None:
                raise RuntimeError("Camera is already started")

            camera, continuous = self._open_camera(self._config.index)
            try:
                self._configure(camera, continuous)
                camera.start(show_preview=False)
                self._wait(self._config.warmup_seconds)
            except BaseException:
                camera.close()
                raise
            self._camera = camera

    def _configure(self, camera: "Picamera2", continuous: "controls.AfModeEnum") -> None:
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

    def capture(
        self, path: Path, capture_format: CaptureFormat = CaptureFormat.JPG
    ) -> dict[str, Any]:
        """Write the selected format and return frame metadata."""
        with self._lock:
            if self._camera is None:
                raise RuntimeError("Camera is not started")
            if capture_format is CaptureFormat.RAW:
                with self._camera.captured_request() as request:
                    request.save_dng(str(path))
                    return request.get_metadata()
            return self._camera.capture_file(str(path), format="jpeg")

    def close(self) -> None:
        """Wait for any capture to finish, then stop and release the camera."""
        with self._lock:
            if self._camera is not None:
                # Picamera2.close() stops the stream before releasing the camera.
                self._camera.close()
                self._camera = None
