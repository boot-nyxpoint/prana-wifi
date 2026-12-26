"""Device state shared by the local and the cloud connection."""

from __future__ import annotations

from dataclasses import dataclass
from math import log2
import struct
from typing import Any

from .const import DISPLAY_ITEMS

# Where the state block tells what the display shows; older blocks end before it.
DISPLAY_OFFSET = 90
_DISPLAYED = {number: item for item, number in DISPLAY_ITEMS.items()}


class PranaStateError(Exception):
    """A state payload that cannot be parsed."""


@dataclass(frozen=True, slots=True)
class PranaState:
    """State of a Prana device.

    The mode fields are named after the PRESET_* constants. `night` and
    `boost` are None when the connection does not report them, `auto_plus`
    when the device does not have that mode. The positions are those of the
    Fresh air and the Extract mode of a Prana Neo (0 is off), which only the
    local API reports.
    """

    on: bool
    input_on: bool
    input_speed: int
    output_on: bool
    output_speed: int
    bound: bool
    # None when the device left it out of an answer.
    brightness: int | None
    heating: bool
    winter: bool
    auto: bool
    auto_plus: bool | None
    night: bool | None
    boost: bool | None
    max_speed: int | None = None
    tvoc: int | None = None
    co2eq: int | None = None
    humidity: int | None = None
    atm: int | None = None
    inside_t_in: float | None = None
    inside_t_out: float | None = None
    outside_t: float | None = None
    # Second inside probe, which only some models have.
    inside_t_2: float | None = None
    # What the display shows (a key of DISPLAY_ITEMS), None when it is not known.
    display: str | None = None
    fresh_air_position: int | None = None
    extract_position: int | None = None
    # When the device reported the state, in seconds since the epoch: the cloud
    # can have an old one. None for a state that was just read.
    reported: float | None = None


def _reading(state: bytes, offset: int) -> int | None:
    """Return a sensor value of the state block, None when the device has none.

    The top bit of a value tells that there is one.
    """
    value = struct.unpack_from(">H", state, offset)[0]
    return value & 0x7FFF if value & 0x8000 else None


def _temperature(state: bytes, offset: int) -> float | None:
    """Return a temperature: tenths of a degree, with a bit for the sign."""
    value = _reading(state, offset)
    if value is None:
        return None
    degrees = (value & 0x3FFF) / 10
    return -degrees if value & 0x4000 else degrees


def parse_state_block(state: bytes) -> PranaState:
    """Parse the state block of a device, as the cloud and Bluetooth relay it."""
    try:
        # One byte, with the same top bit.
        humidity: int | None = state[51] & 0x7F if state[51] & 0x80 else None
        if humidity is not None and humidity > 100:
            humidity = None

        input_on = bool(state[19])
        output_on = bool(state[23])
        return PranaState(
            on=bool(state[1]),
            input_on=input_on,
            input_speed=state[21] // 10 if input_on else 0,
            output_on=output_on,
            output_speed=state[25] // 10 if output_on else 0,
            bound=bool(state[13]),
            brightness=int(log2(state[3]) + 1) if state[3] else 0,
            heating=bool(state[5]),
            winter=bool(state[33]),
            auto=state[11] == 1,
            auto_plus=state[11] == 2,
            night=bool(state[7]),
            boost=bool(state[9]),
            tvoc=_reading(state, 54),
            co2eq=_reading(state, 52),
            humidity=humidity,
            atm=_reading(state, 68),
            inside_t_in=_temperature(state, 45),
            inside_t_out=_temperature(state, 39),
            outside_t=_temperature(state, 42),
            inside_t_2=_temperature(state, 48),
            display=(
                _DISPLAYED.get(state[DISPLAY_OFFSET])
                if len(state) > DISPLAY_OFFSET
                else None
            ),
        )
    except (IndexError, struct.error) as err:
        raise PranaStateError(f"Unexpected state: {state.hex()}") from err


def parse_cloud_state(raw: str) -> PranaState:
    """Parse the hex encoded `state` attribute of the cloud API."""
    try:
        return parse_state_block(bytes.fromhex(raw))
    except (TypeError, ValueError) as err:
        raise PranaStateError(f"Unexpected cloud state: {raw!r}") from err


# The readings a device sends to the cloud every minute: the name the cloud
# has for each, with the PranaState field, the range and the kind of number.
TELEMETRY: dict[str, tuple[str, float, float, type]] = {
    "co2": ("co2eq", 0, 0xFFFF, int),
    "voc": ("tvoc", 0, 0xFFFF, int),
    "humidity": ("humidity", 0, 100, int),
    "pressure": ("atm", 0, 0xFFFF, int),
    "temperature_1": ("inside_t_out", -1638.3, 1638.3, float),
    "temperature_2": ("outside_t", -1638.3, 1638.3, float),
    "temperature_3": ("inside_t_in", -1638.3, 1638.3, float),
}

# Readings by PranaState field: the value, and when the device reported it
# (seconds since the epoch).
type Telemetry = dict[str, tuple[float, float]]


def parse_telemetry(values: Any) -> Telemetry:
    """Parse readings as the cloud has them: [milliseconds, text] pairs by name.

    What is no reading is left out.
    """
    readings: Telemetry = {}
    if not isinstance(values, dict):
        return readings
    for key, (name, low, high, kind) in TELEMETRY.items():
        try:
            reported, raw = values[key][-1]
            value = float(raw)
            reported = reported / 1000
        except (KeyError, IndexError, TypeError, ValueError):
            continue
        if low <= value <= high:
            readings[name] = (kind(value), reported)
    return readings


def _flag(data: dict[str, Any], key: str) -> bool | None:
    """Return a flag of the local state, None when the firmware omits it."""
    value = data.get(key)
    return None if value is None else bool(value)


# The most speeds a device is taken to have.
MAX_SPEED_STEPS = 20


def _number(data: dict[str, Any], key: str, low: int, high: int) -> int | None:
    """Return a number of the local state, None when it is missing or not one.

    The answer comes from the network, where anything can answer.
    """
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if low <= value <= high else None


def _tenths(data: dict[str, Any], key: str) -> float | None:
    """Return a local temperature, reported in tenths of a degree."""
    value = _number(data, key, -0x3FFF, 0x3FFF)
    return None if value is None else value / 10


def _steps(value: Any, limit: int) -> int:
    """Return a speed of the local state, which is a small whole number."""
    steps = int(value)
    if not 0 <= steps <= limit:
        raise ValueError(f"Not a speed: {value!r}")
    return steps


def parse_local_state(data: Any) -> PranaState:
    """Parse the JSON body of `GET /getState` of the local API."""
    try:
        bound = bool(data["bound"])
        # In bound mode both motors follow the `bounded` fan.
        supply = data["bounded" if bound else "supply"]
        extract = data["bounded" if bound else "extract"]
        input_on = bool(supply["is_on"])
        output_on = bool(extract["is_on"])
        # max_speed is reported in tenths of a step (60 = 6 steps).
        max_speed = _steps(supply.get("max_speed") or 0, MAX_SPEED_STEPS * 10)
        return PranaState(
            on=input_on or output_on,
            input_on=input_on,
            # A mode of a Prana Neo drives a motor a step above the highest speed.
            input_speed=_steps(supply["speed"], MAX_SPEED_STEPS + 1) if input_on else 0,
            output_on=output_on,
            output_speed=_steps(extract["speed"], MAX_SPEED_STEPS + 1) if output_on else 0,
            bound=bound,
            brightness=_number(data, "brightness", 0, 6),
            heating=bool(data.get("heater")),
            winter=bool(data.get("winter")),
            auto=bool(data.get("auto")),
            auto_plus=_flag(data, "auto_plus"),
            night=_flag(data, "night"),
            boost=_flag(data, "boost"),
            max_speed=(max_speed // 10 if max_speed >= 10 else max_speed) or None,
            tvoc=_number(data, "voc", 0, 0xFFFF),
            co2eq=_number(data, "co2", 0, 0xFFFF),
            humidity=_number(data, "humidity", 0, 100),
            atm=_number(data, "air_pressure", 0, 0xFFFF),
            inside_t_in=_tenths(data, "inside_temperature"),
            inside_t_out=_tenths(data, "outside_temperature_2"),
            outside_t=_tenths(data, "outside_temperature"),
            inside_t_2=_tenths(data, "inside_temperature_2"),
            fresh_air_position=_number(data, "fresh_air_position", 0, 3),
            extract_position=_number(data, "extract_position", 0, 3),
        )
    except (KeyError, TypeError, ValueError, OverflowError) as err:
        raise PranaStateError(f"Unexpected local state: {data!r:.300}") from err
