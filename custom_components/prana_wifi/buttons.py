"""Buttons of the Prana remote control.

The cloud and Bluetooth both control a device by pressing them.
"""

from __future__ import annotations

from typing import Protocol

from .const import (
    DISPLAY_ITEMS,
    PRESET_AUTO,
    PRESET_AUTO_PLUS,
    PRESET_BOOST,
    PRESET_BOUND,
    PRESET_HEATING,
    PRESET_NIGHT,
    PRESET_WINTER,
)
from .state import PranaState

# Older devices turn off with the first and on with the second. Newer ones
# (firmware 49) take either to do the other of what they do.
POWER_OFF = 1
POWER_ON = 10
# Each of these turns what it controls on when it is off, and off when it is on.
INPUT_FAN = 13
OUTPUT_FAN = 16

# Buttons that every device has. Older devices have only these to change a
# speed, one step at a time, and to go from manual to Auto, to Auto+ and back.
BOTH_DOWN = 11
BOTH_UP = 12
INPUT_UP = 14
INPUT_DOWN = 15
OUTPUT_UP = 17
OUTPUT_DOWN = 18
AUTO_CYCLE = 24

MODES = {
    PRESET_HEATING: 5,
    PRESET_WINTER: 22,
    PRESET_AUTO: 67,
    PRESET_AUTO_PLUS: 68,
    PRESET_BOUND: 9,
    # These two only turn their mode on, which also ends an automatic mode.
    # A speed or an automatic mode ends them.
    PRESET_NIGHT: 6,
    PRESET_BOOST: 7,
}


def speed(speed: int) -> int:
    """Return the button that sets both fans to a speed and binds them."""
    return 50 + speed


def input_speed(speed: int) -> int:
    """Return the button that sets the input fan to a speed and unbinds the fans."""
    return 30 + speed


def output_speed(speed: int) -> int:
    """Return the button that sets the output fan to a speed and unbinds the fans."""
    return 40 + speed


def brightness(level: int) -> int:
    """Return the button for a display brightness level; 0 is off."""
    return 110 + level


def display(item: str) -> int:
    """Return the button that makes the display show an item of DISPLAY_ITEMS."""
    return 90 + DISPLAY_ITEMS[item]


def step(state: PranaState, speed: int, fan: str | None = None) -> int:
    """Return the next button every device has, on the way to a speed.

    `fan` is "input" or "output"; None is both fans, which the buttons bind.
    """
    if not state.on:
        return POWER_ON
    if fan != "output" and not state.input_on:
        return INPUT_FAN
    if fan != "input" and not state.output_on:
        return OUTPUT_FAN
    if fan is None:
        return BOTH_UP if state.input_speed < speed else BOTH_DOWN
    if fan == "input":
        return INPUT_UP if state.input_speed < speed else INPUT_DOWN
    return OUTPUT_UP if state.output_speed < speed else OUTPUT_DOWN


class PranaRemote(Protocol):
    """Something that presses the buttons of one device."""

    # Whether `get_state` reads the device, rather than returning what is known.
    fresh: bool

    async def get_state(self) -> PranaState | None:
        """Return the state of the device, None if it is not known."""

    async def press(self, button: int) -> None:
        """Press a button."""
