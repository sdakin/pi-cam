"""Entry point, configuration validation, logging and signal handling."""

import argparse
import logging
import signal
from collections.abc import Sequence
from functools import partial
from pathlib import Path

from app_controller import AppController
from button_controller import ButtonController
from camera_controller import CameraController
from capture_format import CaptureFormat, FormatPreference
from config import ConfigError, load_config
from display_controller import DisplayController, open_pioled

logger = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capture a RAW DNG or JPEG on each accepted press.")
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
    display = None
    if config.display_enabled:
        display = DisplayController(
            config.output_dir, open_display=partial(open_pioled, config.display_rotation)
        )
    app = AppController(
        ButtonController(config.gpio, format_gpio=config.format_gpio),
        CameraController(config.camera),
        config.output_dir,
        preference=FormatPreference(config_path.with_name(f"{config_path.name}.preferences")),
        startup_format=args.format,
        display=display,
    )

    def request_stop(_signum, _frame):
        app.request_stop()

    previous_sigint = signal.signal(signal.SIGINT, request_stop)
    previous_sigterm = signal.signal(signal.SIGTERM, request_stop)
    try:
        app.run()
    except Exception:
        logger.exception("Camera application failed")
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        signal.signal(signal.SIGINT, previous_sigint)
    logger.info("Camera application stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
