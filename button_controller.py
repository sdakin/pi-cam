"""GPIO Zero button ownership and debounced press events."""

from collections.abc import Callable
from contextlib import ExitStack
from typing import TYPE_CHECKING

from config import GpioConfig

if TYPE_CHECKING:
    from gpiozero.pins import Factory


class ButtonController:
    """Own the buttons and forward presses to nonblocking callbacks."""

    def __init__(
        self, config: GpioConfig, *, format_gpio: GpioConfig | None = None,
        meter_gpio: GpioConfig | None = None,
        pin_factory: "Factory | None" = None,
    ):
        self._config = config
        self._format_gpio = format_gpio
        self._meter_gpio = meter_gpio
        self._pin_factory = pin_factory
        self._resources: ExitStack | None = None

    def start(
        self, on_press: Callable[[], None],
        on_format: Callable[[], None] | None = None,
        on_meter: Callable[[], None] | None = None,
    ) -> None:
        """Open the input and begin forwarding new presses."""
        if self._resources is not None:
            raise RuntimeError("Button is already started")

        from gpiozero import Button

        with ExitStack() as resources:
            factory = self._pin_factory
            if factory is None:
                from gpiozero.pins.lgpio import LGPIOFactory

                factory = LGPIOFactory()
                resources.callback(factory.close)

            def register(config: GpioConfig, callback: Callable[[], None]) -> None:
                button = resources.enter_context(
                    Button(
                        config.pin,
                        pull_up=config.pull_up,
                        bounce_time=config.debounce_seconds or None,
                        pin_factory=factory,
                    )
                )
                resources.callback(setattr, button, "when_pressed", None)
                button.when_pressed = callback

            register(self._config, on_press)
            if self._format_gpio is not None and on_format is not None:
                register(self._format_gpio, on_format)
            if self._meter_gpio is not None and on_meter is not None:
                register(self._meter_gpio, on_meter)
            self._resources = resources.pop_all()

    def close(self) -> None:
        """Detach the callback and release GPIO resources owned by this controller."""
        if self._resources is not None:
            resources, self._resources = self._resources, None
            resources.close()
