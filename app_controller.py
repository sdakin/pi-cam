"""Application state machine, capture admission and worker lifecycle."""

import logging
from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime
from itertools import count
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import Condition, Thread
from time import monotonic
from typing import Protocol

from capture_format import CaptureFormat, FormatPreference
from display_controller import status_rows

logger = logging.getLogger(__name__)


class Button(Protocol):
    def start(self, on_press: Callable[[], None], on_format: Callable[[], None]) -> None: ...
    def close(self) -> None: ...


class Camera(Protocol):
    def start(self) -> None: ...
    def capture(self, path: Path, capture_format: CaptureFormat) -> object: ...
    def close(self) -> None: ...


class Display(Protocol):
    def start(self, capture_format: CaptureFormat) -> None: ...
    def update(self, status: str, capture_format: CaptureFormat) -> None: ...
    def close(self) -> None: ...


class AppController:
    """Run one application session with a single capture worker."""

    def __init__(
        self,
        button: Button,
        camera: Camera,
        output_dir: Path,
        *,
        preference: FormatPreference,
        startup_format: CaptureFormat | None = None,
        display: Display | None = None,
        now: Callable[[], datetime] = datetime.now,
    ) -> None:
        self._button = button
        self._camera = camera
        self._output_dir = output_dir
        self._now = now
        self._preference = preference
        self._startup_format = startup_format
        self._display = display
        self._format = CaptureFormat.RAW
        self._condition = Condition()
        self._ready = False
        self._pending_since: float | None = None
        self._pending_format: CaptureFormat | None = None
        self._stop_requested = False
        self._worker_error: Exception | None = None

    def request_stop(self) -> None:
        """Request shutdown without taking a lock, including from a signal handler."""
        self._stop_requested = True

    def run(self) -> None:
        """Start hardware, wait for shutdown, and release all acquired resources."""
        with ExitStack() as cleanup:
            self._format = self._startup_format or self._preference.load()
            if self._startup_format is not None:
                self._preference.save(self._format)
            logger.info("Capture format: %s", self._format.upper())
            self._check_output_dir()
            if self._stop_requested:
                return
            if self._display is not None:
                self._display.start(self._format)
                cleanup.callback(self._display.close)
            cleanup.callback(self._camera.close)
            self._camera.start()
            if self._stop_requested:
                return

            worker = Thread(target=self._capture_loop, name="capture-worker")
            worker.start()
            # ExitStack runs these in reverse order, with the camera closing last.
            cleanup.callback(worker.join)
            cleanup.callback(self._button.close)
            cleanup.callback(self._stop_worker)
            with self._condition:
                self._show_status("Ready")
                startup_format = self._format
                self._ready = True
            self._button.start(self._on_press, self._on_format)
            logger.info("Ready. Saving captures to %s", self._output_dir)
            if logger.isEnabledFor(logging.INFO):
                try:
                    _, *details = status_rows(self._output_dir, "Ready", startup_format)
                except OSError:
                    logger.warning("Could not read capture directory status", exc_info=True)
                else:
                    for line in details:
                        logger.info("%s", line)

            with self._condition:
                # The signal handler only sets a flag. A bounded wait observes it
                # even when no button or worker event arrives.
                while not self._stop_requested:
                    self._condition.wait(timeout=0.1)

        if self._worker_error is not None:
            raise RuntimeError("Capture worker failed") from self._worker_error

    def _check_output_dir(self) -> None:
        self._output_dir.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".capture-check-", dir=self._output_dir) as check:
            source = Path(check) / "source"
            source.write_bytes(b"")
            (source.parent / "link").hardlink_to(source)

    def _on_press(self) -> None:
        with self._condition:
            if self._ready and not self._stop_requested:
                # Reserve the capture before waking the worker.
                self._ready = False
                self._pending_since = monotonic()
                self._condition.notify_all()

    def _stop_worker(self) -> None:
        with self._condition:
            self.request_stop()
            self._condition.notify_all()

    def _on_format(self) -> None:
        with self._condition:
            if self._ready and not self._stop_requested:
                self._ready = False
                self._pending_format = (
                    CaptureFormat.JPG if self._format is CaptureFormat.RAW else CaptureFormat.RAW
                )
                self._condition.notify_all()

    def _capture_loop(self) -> None:
        while True:
            with self._condition:
                self._condition.wait_for(
                    lambda: self._pending_since is not None
                    or self._pending_format is not None
                    or self._stop_requested
                )
                accepted = self._pending_since
                selection = self._pending_format
                if accepted is None and selection is None:
                    return
                self._pending_since = None
                self._pending_format = None

            status = "Ready"
            try:
                if selection is not None:
                    if not self._save_format(selection):
                        status = "Format not saved"
                elif accepted is not None:
                    self._show_status("Saving")
                    self._capture(accepted)
            except OSError:
                logger.exception("Capture storage error in %s", self._output_dir)
                status = "Capture failed"
            except Exception as error:
                self._show_status("Capture failed")
                self._worker_error = error
                self._stop_worker()
                return

            with self._condition:
                self._show_status(status)
                self._ready = not self._stop_requested
                self._condition.notify_all()

    def _show_status(self, status: str) -> None:
        if self._display is not None:
            self._display.update(status, self._format)

    def _save_format(self, selection: CaptureFormat) -> bool:
        try:
            self._preference.save(selection)
        except OSError:
            logger.exception("Could not save capture format to %s", self._preference.path)
            return False
        self._format = selection
        logger.info("Capture format: %s", selection.upper())
        return True

    def _capture(self, accepted: float) -> None:
        started = monotonic()
        timestamp = self._now().strftime("%Y%m%d-%H%M%S")
        with NamedTemporaryFile(
            dir=self._output_dir, prefix=".capture-", suffix=".tmp"
        ) as staged:
            source = Path(staged.name)
            try:
                self._camera.capture(source, self._format)
            except OSError as error:
                # A failed Picamera2 capture may leave its stream unusable.
                raise RuntimeError(f"Camera failed while writing {source}") from error
            final = self._publish(source, timestamp)
            published = monotonic()
            logger.info("Saved %s in %.3f seconds", final, published - started)
            label = "DNG" if self._format is CaptureFormat.RAW else "JPEG"
            logger.debug("Press to %s publication: %.1f ms", label, (published - accepted) * 1000)

    def _publish(self, source: Path, timestamp: str) -> Path:
        for number in count(1):
            stem = timestamp if number == 1 else f"{timestamp}-{number:02d}"
            destination = self._output_dir / f"{stem}{self._format.suffix}"
            try:
                # Linking publishes the complete JPEG and fails if the name exists.
                destination.hardlink_to(source)
            except FileExistsError:
                continue
            return destination
