"""Render camera status on an optional 128x32 SSD1306 PiOLED."""

import logging
import os
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from shutil import disk_usage
from threading import Condition, Thread

from capture_format import CaptureFormat

logger = logging.getLogger(__name__)
DISPLAY_SIZE = (128, 32)
BYTES_PER_SHOT = {CaptureFormat.RAW: 23_888_608, CaptureFormat.JPG: 2_500_000}
DisplayRows = tuple[str, str, str]


def _storage_counts(output_dir: Path, capture_format: CaptureFormat) -> tuple[int, int]:
    with os.scandir(output_dir) as entries:
        saved = sum(
            entry.is_file(follow_symlinks=False)
            for entry in entries
            if not entry.name.startswith(".")
            and Path(entry.name).suffix.lower() in {".jpg", ".jpeg", ".dng"}
        )
    left = disk_usage(output_dir).free // BYTES_PER_SHOT[capture_format]
    return saved, left


def status_rows(
    output_dir: Path, status: str, capture_format: CaptureFormat
) -> tuple[str, str, str, str]:
    saved, left = _storage_counts(output_dir, capture_format)
    return status, f"Format  {capture_format.upper()}", f"Saved   {saved}", f"Left    ~{left}"


@contextmanager
def open_pioled(rotation: int = 0) -> Iterator[Callable[[DisplayRows], None]]:
    from luma.core.interface.serial import i2c
    from luma.oled.device import ssd1306
    from PIL import Image, ImageDraw, ImageFont
    from smbus2 import SMBus

    font = ImageFont.truetype("DejaVuSans.ttf", size=11)
    baselines = (8, 19, 30)
    with SMBus(1) as bus:
        serial = i2c(bus=bus, address=0x3C)
        device = ssd1306(
            serial, width=DISPLAY_SIZE[0], height=DISPLAY_SIZE[1], rotate=rotation // 90
        )

        def show(rows: DisplayRows) -> None:
            frame = Image.new("1", DISPLAY_SIZE)
            draw = ImageDraw.Draw(frame)
            for baseline, line, line_font in zip(baselines, rows, (font, font, font)):
                while line_font.getbbox(line, anchor="ls")[2] > DISPLAY_SIZE[0]:
                    line_font = line_font.font_variant(size=line_font.size - 1)
                draw.text((0, baseline), line, font=line_font, fill=1, anchor="ls")
            device.display(frame)

        try:
            yield show
        finally:
            device.cleanup()


class DisplayController:
    """Own the display worker and keep directory scans and I²C off the capture path."""

    def __init__(
        self,
        output_dir: Path,
        *,
        open_display: Callable[[], AbstractContextManager[Callable[[DisplayRows], None]]] = open_pioled,
    ):
        self._output_dir = output_dir
        self._open_display = open_display
        self._condition = Condition()
        self._state = ("Starting", CaptureFormat.RAW)
        self._dirty = True
        self._closed = False
        self._worker = Thread(target=self._run, name="pioled")

    def start(self, capture_format: CaptureFormat) -> None:
        self.update("Starting", capture_format)
        self._worker.start()

    def update(self, status: str, capture_format: CaptureFormat) -> None:
        with self._condition:
            self._state = (status, capture_format)
            self._dirty = True
            self._condition.notify()

    def close(self) -> None:
        with self._condition:
            self._closed = True
            self._condition.notify()
        self._worker.join()

    def _run(self) -> None:
        try:
            with self._open_display() as show:
                previous = None
                while True:
                    with self._condition:
                        self._condition.wait_for(lambda: self._dirty or self._closed, timeout=5)
                        if self._closed:
                            return
                        status, capture_format = self._state
                        self._dirty = False
                    saved, left = _storage_counts(self._output_dir, capture_format)
                    rows = status, f"Format  {capture_format.upper()}", f"Photos {saved} [{left}]"
                    if rows != previous:
                        show(rows)
                        previous = rows
        except Exception:
            logger.exception("PiOLED display unavailable for this session")
