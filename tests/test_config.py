"""Configuration validation without GPIO or camera hardware."""

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from config import NATIVE_SIZE, ConfigError, load_config


VALID_TOML = """
[gpio]
pin = 17
pull_up = true
debounce_seconds = 0.05
[camera]
index = 0
width = 4608
height = 2592
warmup_seconds = 2.0
autofocus = "continuous"
auto_exposure = true
auto_white_balance = true
jpeg_quality = 95
hdr = false
[storage]
output_dir = "captures"
[logging]
level = "INFO"
"""


class ConfigTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "config.toml"

    def test_resolves_relative_output_from_config_directory(self):
        self.path.write_text(VALID_TOML, encoding="utf-8")
        config = load_config(self.path)
        self.assertEqual(config.output_dir, self.path.parent.resolve() / "captures")
        self.assertFalse(config.output_dir.exists())
        self.assertEqual(config.camera.size, NATIVE_SIZE)
        self.assertEqual(config.gpio.pin, 17)
        self.assertIsNone(config.format_gpio)
        self.assertEqual(config.standby_seconds, 60)

    def test_standby_timeout(self):
        for value, expected in (("12.5", 12.5), ("0", 0)):
            self.path.write_text(VALID_TOML.replace("[camera]", f"[camera]\nstandby_seconds = {value}"))
            self.assertEqual(load_config(self.path).standby_seconds, expected)
        for invalid in ("-1", "inf", "nan", "true"):
            self.path.write_text(VALID_TOML.replace("[camera]", f"[camera]\nstandby_seconds = {invalid}"))
            with self.assertRaisesRegex(ConfigError, "camera.standby_seconds"):
                load_config(self.path)

    def test_optional_format_pin_must_be_distinct(self):
        self.path.write_text(VALID_TOML.replace("pin = 17", "pin = 17\nformat_pin = 27"))
        self.assertEqual(load_config(self.path).format_gpio.pin, 27)
        self.path.write_text(VALID_TOML.replace("pin = 17", "pin = 17\nformat_pin = 17"))
        with self.assertRaisesRegex(ConfigError, "gpio.format_pin"):
            load_config(self.path)

    def test_display_configuration(self):
        self.path.write_text(VALID_TOML)
        self.assertFalse(load_config(self.path).display_enabled)
        enabled = VALID_TOML + "\n[display]\nenabled = true\n"
        self.path.write_text(enabled)
        display_config = load_config(self.path)
        self.assertTrue(display_config.display_enabled)
        self.assertEqual(display_config.display_rotation, 0)
        self.path.write_text(enabled + "rotation = 180\n")
        self.assertEqual(load_config(self.path).display_rotation, 180)
        for invalid in ("90", "true"):
            self.path.write_text(enabled + f"rotation = {invalid}\n")
            with self.assertRaisesRegex(ConfigError, "display.rotation"):
                load_config(self.path)
        self.path.write_text(enabled.replace("pin = 17", "pin = 3"))
        with self.assertRaisesRegex(ConfigError, "BCM 2 and 3"):
            load_config(self.path)

    def test_meter_pin_is_optional_and_validated_against_other_inputs(self):
        self.path.write_text(VALID_TOML)
        self.assertIsNone(load_config(self.path).meter_gpio)
        for pin in (22, 17, 27, 3, 28):
            with self.subTest(pin=pin):
                self.path.write_text(
                    VALID_TOML.replace("[gpio]", f"[gpio]\nformat_pin = 27\nmeter_pin = {pin}")
                    + "\n[display]\nenabled = true\n"
                )
                if pin == 22:
                    self.assertEqual(load_config(self.path).meter_gpio.pin, 22)
                else:
                    with self.assertRaises(ConfigError):
                        load_config(self.path)

    def test_rejects_invalid_fields(self):
        for old, new, field in (
            ("pin = 17", "pin = true", "gpio.pin"),
            ("debounce_seconds = 0.05", "debounce_seconds = inf", "gpio.debounce_seconds"),
            ("index = 0", "index = -1", "camera.index"),
            ("width = 4608", "width = 1920", "camera.width"),
            ('autofocus = "continuous"', 'autofocus = "manual"', "camera.autofocus"),
            ("hdr = false", "hdr = true", "camera.hdr"),
            ("jpeg_quality = 95", "jpeg_quality = 101", "camera.jpeg_quality"),
            ('output_dir = "captures"', 'output_dir = ""', "storage.output_dir"),
            ('level = "INFO"', 'level = "ALL"', "logging.level"),
        ):
            with self.subTest(field=field):
                self.path.write_text(VALID_TOML.replace(old, new, 1), encoding="utf-8")
                with self.assertRaises(ConfigError) as raised:
                    load_config(self.path)
                self.assertIn(field, str(raised.exception))
