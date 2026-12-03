"""Load and validate the camera application's TOML configuration."""

import math
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

NATIVE_SIZE = (4608, 2592)
DEFAULT_STANDBY_SECONDS = 60.0


class ConfigError(ValueError):
    """A configuration file is unreadable or contains invalid settings."""


@dataclass(frozen=True)
class GpioConfig:
    pin: int
    pull_up: bool
    debounce_seconds: float


@dataclass(frozen=True)
class CameraConfig:
    index: int
    size: tuple[int, int]
    warmup_seconds: float
    auto_exposure: bool
    auto_white_balance: bool
    jpeg_quality: int


@dataclass(frozen=True)
class Config:
    gpio: GpioConfig
    camera: CameraConfig
    output_dir: Path
    log_level: str
    format_gpio: GpioConfig | None = None
    display_enabled: bool = False
    display_rotation: int = 0
    standby_seconds: float = DEFAULT_STANDBY_SECONDS
    meter_gpio: GpioConfig | None = None


def _field(data: dict[str, Any], section: str, key: str, *types: type) -> Any:
    table = data.get(section)
    if not isinstance(table, dict):
        raise ConfigError(f"[{section}] must be a table")
    value = table.get(key)
    if type(value) not in types:
        expected = " or ".join(kind.__name__ for kind in types)
        raise ConfigError(f"{section}.{key} must be {expected}")
    return value


def _seconds(data: dict[str, Any], section: str, key: str) -> float:
    try:
        value = float(_field(data, section, key, int, float))
    except OverflowError as error:
        raise ConfigError(f"{section}.{key} must be finite and nonnegative") from error
    if not math.isfinite(value) or value < 0:
        raise ConfigError(f"{section}.{key} must be finite and nonnegative")
    return value


def _validate(data: dict[str, Any], base_dir: Path) -> Config:
    pin = _field(data, "gpio", "pin", int)
    if not 2 <= pin <= 27:
        raise ConfigError("gpio.pin must be a BCM header pin from 2 through 27")
    gpio = GpioConfig(
        pin=pin,
        pull_up=_field(data, "gpio", "pull_up", bool),
        debounce_seconds=_seconds(data, "gpio", "debounce_seconds"),
    )
    format_gpio = None
    if "format_pin" in data["gpio"]:
        format_pin = _field(data, "gpio", "format_pin", int)
        if not 2 <= format_pin <= 27 or format_pin == pin:
            raise ConfigError(
                "gpio.format_pin must be a BCM header pin from 2 through 27 distinct from gpio.pin"
            )
        format_gpio = GpioConfig(format_pin, gpio.pull_up, gpio.debounce_seconds)
    meter_gpio = None
    if "meter_pin" in data["gpio"]:
        meter_pin = _field(data, "gpio", "meter_pin", int)
        if not 2 <= meter_pin <= 27 or meter_pin == pin or (
            format_gpio is not None and meter_pin == format_gpio.pin
        ):
            raise ConfigError(
                "gpio.meter_pin must be a BCM header pin from 2 through 27 distinct from other buttons"
            )
        meter_gpio = GpioConfig(meter_pin, gpio.pull_up, gpio.debounce_seconds)

    index = _field(data, "camera", "index", int)
    if index < 0:
        raise ConfigError("camera.index must be nonnegative")
    size = (_field(data, "camera", "width", int), _field(data, "camera", "height", int))
    if size != NATIVE_SIZE:
        raise ConfigError("camera.width and camera.height must be 4608 and 2592")
    if _field(data, "camera", "autofocus", str) != "continuous":
        raise ConfigError("camera.autofocus must be 'continuous'")
    if "hdr" in data["camera"] and _field(data, "camera", "hdr", bool):
        raise ConfigError("camera.hdr must be false")
    quality = _field(data, "camera", "jpeg_quality", int)
    if not 1 <= quality <= 100:
        raise ConfigError("camera.jpeg_quality must be from 1 through 100")
    camera = CameraConfig(
        index=index,
        size=size,
        warmup_seconds=_seconds(data, "camera", "warmup_seconds"),
        auto_exposure=_field(data, "camera", "auto_exposure", bool),
        auto_white_balance=_field(data, "camera", "auto_white_balance", bool),
        jpeg_quality=quality,
    )

    output = _field(data, "storage", "output_dir", str)
    if not output.strip() or "\0" in output:
        raise ConfigError("storage.output_dir must be a nonempty directory path")
    output_dir = (base_dir / output).resolve()
    if output_dir.exists() and not output_dir.is_dir():
        raise ConfigError(f"storage.output_dir is not a directory: {output_dir}")

    level = _field(data, "logging", "level", str).upper()
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ConfigError(f"Unsupported logging.level: {level!r}")
    display_enabled = "display" in data and _field(data, "display", "enabled", bool)
    display_rotation = 0
    if "display" in data and "rotation" in data["display"]:
        display_rotation = _field(data, "display", "rotation", int)
        if display_rotation not in (0, 180):
            raise ConfigError("display.rotation must be 0 or 180 degrees")
    if display_enabled and any(
        button is not None and button.pin in (2, 3) for button in (gpio, format_gpio, meter_gpio)
    ):
        raise ConfigError("PiOLED uses BCM 2 and 3, which must be free of button inputs")
    standby_seconds = DEFAULT_STANDBY_SECONDS
    if "standby_seconds" in data["camera"]:
        standby_seconds = _seconds(data, "camera", "standby_seconds")
    return Config(
        gpio, camera, output_dir, level, format_gpio, display_enabled, display_rotation,
        standby_seconds, meter_gpio,
    )


def load_config(path: Path) -> Config:
    """Load settings and resolve output paths relative to the config file."""
    try:
        with path.open("rb") as source:
            data = tomllib.load(source)
        return _validate(data, path.resolve().parent)
    except (OSError, RuntimeError, ValueError) as error:
        raise ConfigError(f"{path}: {error}") from error
