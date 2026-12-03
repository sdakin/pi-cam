"""Entry point, configuration validation, logging and signal handling."""

import argparse
import logging
import math
import signal
from collections.abc import Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path

from app_controller import AppController
from button_controller import ButtonController
from camera_controller import CameraController
from capture_format import CaptureFormat, FormatPreference
from config import ConfigError, load_config
from display_controller import DisplayController, open_pioled

logger = logging.getLogger(__name__)


def _keep_picamera2_message(record: logging.LogRecord) -> bool:
    return record.getMessage() not in {"Camera started", "Camera stopped"}


def _nonnegative_seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected finite, nonnegative seconds") from error
    if not math.isfinite(seconds) or seconds < 0:
        raise argparse.ArgumentTypeError("expected finite, nonnegative seconds")
    return seconds


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capture a RAW DNG or JPEG when the camera is ready.")
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).resolve().with_name("config.toml"),
        help="TOML configuration file (default: config.toml beside main.py)",
    )
    parser.add_argument(
        "--format", type=CaptureFormat, choices=list(CaptureFormat),
        help="select and save the startup format (default: saved preference or raw)",
    )
    parser.add_argument(
        "--standby-seconds", type=_nonnegative_seconds,
        help="seconds of inactivity before Standby (default: config or 60; 0 disables)",
    )
    parser.add_argument(
        "--warmup-seconds", type=_nonnegative_seconds,
        help="camera settling time at launch and after Standby (default: config, normally 2)",
    )
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
    except ConfigError as error:
        logger.error("Configuration error: %s", error)
        return 1

    logging.basicConfig(
        level=config.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    config_path = args.config.resolve()
    camera_config = config.camera
    if args.warmup_seconds is not None:
        camera_config = replace(camera_config, warmup_seconds=args.warmup_seconds)
    display = None
    if config.display_enabled:
        display = DisplayController(
            config.output_dir, open_display=partial(open_pioled, config.display_rotation)
        )
    app = AppController(
        ButtonController(config.gpio, format_gpio=config.format_gpio, meter_gpio=config.meter_gpio),
        CameraController(camera_config),
        config.output_dir,
        preference=FormatPreference(config_path.with_name(f"{config_path.name}.preferences")),
        startup_format=args.format,
        display=display,
        standby_seconds=(
            config.standby_seconds if args.standby_seconds is None else args.standby_seconds
        ),
    )

    def request_stop(_signum, _frame):
        app.request_stop()

    previous_sigint = signal.signal(signal.SIGINT, request_stop)
    previous_sigterm = signal.signal(signal.SIGTERM, request_stop)
    camera_logger = logging.getLogger("picamera2.picamera2")
    camera_logger.addFilter(_keep_picamera2_message)
    try:
        app.run()
    except Exception:
        logger.exception("Camera application failed")
        return 1
    finally:
        camera_logger.removeFilter(_keep_picamera2_message)
        signal.signal(signal.SIGTERM, previous_sigterm)
        signal.signal(signal.SIGINT, previous_sigint)
    logger.info("Camera application stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
