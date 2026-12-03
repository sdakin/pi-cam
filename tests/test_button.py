"""Simulated GPIO checks and the explicit on-Pi diagnostic entry point."""

import signal
import unittest
from collections.abc import Callable
from contextlib import redirect_stdout
from io import StringIO
from time import sleep
from typing import TYPE_CHECKING
from unittest.mock import patch

from button_controller import ButtonController
from config import GpioConfig

if TYPE_CHECKING:
    from gpiozero.pins import Factory


# Diagnostic only.
def run_gpio_diagnostic(
    pin_factory: "Factory", wait_for_stop: Callable[[], None]
) -> None:
    """Print button transitions until the caller requests shutdown."""
    from gpiozero import Button

    with Button(17, pull_up=True, bounce_time=0.05, pin_factory=pin_factory) as button:
        button.when_pressed = lambda: print("pressed", flush=True)
        button.when_released = lambda: print("released", flush=True)
        print("Monitoring BCM 17. Press Ctrl+C to exit.", flush=True)
        wait_for_stop()


class GpioDiagnosticTests(unittest.TestCase):
    def setUp(self):
        from gpiozero.pins.mock import MockFactory

        self.factory = MockFactory()
        self.addCleanup(self.factory.close)

    def test_press_hold_release_and_repeat(self):
        output = StringIO()

        def exercise_button():
            pin = self.factory.pin(17)
            self.assertEqual(pin.pull, "up")
            self.assertEqual(pin.bounce, 0.05)
            self.assertTrue(pin.state)

            pin.drive_low()
            self.assertEqual(output.getvalue().splitlines()[1:], ["pressed"])
            pin.drive_low()
            self.assertEqual(output.getvalue().splitlines()[1:], ["pressed"])
            pin.drive_high()
            pin.drive_low()
            pin.drive_high()

        with redirect_stdout(output):
            run_gpio_diagnostic(self.factory, exercise_button)

        self.assertEqual(
            output.getvalue().splitlines()[1:],
            ["pressed", "released", "pressed", "released"],
        )
        self.assertIsNone(self.factory.pin(17).when_changed)

    def test_closes_button_when_wait_fails(self):
        def fail():
            raise RuntimeError("diagnostic interrupted")

        with redirect_stdout(StringIO()), self.assertRaisesRegex(
            RuntimeError, "diagnostic interrupted"
        ):
            run_gpio_diagnostic(self.factory, fail)

        self.assertIsNone(self.factory.pin(17).when_changed)


class ButtonControllerTests(unittest.TestCase):
    def test_buttons_use_separate_pins_and_press_callbacks(self):
        from gpiozero.pins.mock import MockFactory

        factory = MockFactory()
        self.addCleanup(factory.close)
        controller = ButtonController(
            GpioConfig(17, True, 0.05),
            format_gpio=GpioConfig(27, True, 0.05),
            meter_gpio=GpioConfig(22, True, 0.05),
            pin_factory=factory,
        )
        self.addCleanup(controller.close)
        events = []
        controller.start(
            lambda: events.append("shutter"),
            lambda: events.append("format"),
            lambda: events.append("meter"),
        )
        for number in (27, 22, 17):
            pin = factory.pin(number)
            self.assertEqual(pin.pull, "up")
            self.assertEqual(pin.bounce, 0.05)
            pin.drive_low()
            pin.drive_low()
            pin.drive_high()
        self.assertEqual(events, ["format", "meter", "shutter"])
        controller.close()
        for number in (27, 22, 17):
            self.assertIsNone(factory.pin(number).when_changed)

    def test_held_at_startup_requires_release_and_new_press(self):
        from gpiozero.pins.mock import MockFactory

        factory = MockFactory()
        self.addCleanup(factory.close)
        controller = ButtonController(GpioConfig(17, True, 0.05), pin_factory=factory)
        self.addCleanup(controller.close)
        presses = []

        def on_press():
            presses.append("pressed")

        pin = factory.pin(17)
        pin.drive_low()
        # Keep the simulated switch grounded as GPIO Zero sets the pull-up.
        with patch.object(pin, "drive_high"):
            controller.start(on_press)
        self.assertEqual(pin.pull, "up")
        self.assertEqual(pin.bounce, 0.05)
        self.assertEqual(presses, [])
        pin.drive_high()
        self.assertEqual(presses, [])
        pin.drive_low()
        pin.drive_low()
        pin.drive_high()
        self.assertEqual(presses, ["pressed"])

        controller.close()
        controller.close()
        pin.drive_low()
        self.assertEqual(presses, ["pressed"])
        self.assertIsNone(pin.when_changed)


def run_on_pi() -> None:
    from gpiozero.pins.lgpio import LGPIOFactory

    stopping = False

    def request_stop(_signal_number, _frame):
        nonlocal stopping
        stopping = True

    def wait_for_stop():
        while not stopping:
            sleep(0.1)

    previous_sigint = signal.signal(signal.SIGINT, request_stop)
    previous_sigterm = signal.signal(signal.SIGTERM, request_stop)
    try:
        factory = LGPIOFactory()
        try:
            run_gpio_diagnostic(factory, wait_for_stop)
        finally:
            factory.close()
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        signal.signal(signal.SIGINT, previous_sigint)


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--hardware", action="store_true", required=True)
    parser.parse_args()
    run_on_pi()
