"""Capture format and its persisted user preference."""

import os
from enum import StrEnum
from pathlib import Path
from tempfile import NamedTemporaryFile


class CaptureFormat(StrEnum):
    RAW = "raw"
    JPG = "jpg"

    @property
    def suffix(self) -> str:
        return ".dng" if self is CaptureFormat.RAW else ".jpg"


class FormatPreference:
    def __init__(self, path: Path):
        self.path = path

    def load(self) -> CaptureFormat:
        try:
            return CaptureFormat(self.path.read_text(encoding="utf-8").strip())
        except FileNotFoundError:
            return CaptureFormat.RAW
        except ValueError as error:
            raise ValueError(f"Invalid capture format in {self.path}") from error

    def save(self, selection: CaptureFormat) -> None:
        staged = None
        try:
            with NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.path.parent,
                prefix=f".{self.path.name}-", delete=False,
            ) as output:
                staged = Path(output.name)
                output.write(f"{selection}\n")
                output.flush()
                os.fsync(output.fileno())
            staged.replace(self.path)
        finally:
            if staged is not None:
                staged.unlink(missing_ok=True)
