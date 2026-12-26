"""Test parsing of the local and the cloud state, with payloads of real devices."""

import pytest

from custom_components.prana_wifi.state import (
    PranaStateError,
    parse_cloud_state,
    parse_local_state,
)

from .conftest import (
    BIROU_CLOUD,
    BIROU_LOCAL,
    MIC_CLOUD,
    MIC_LOCAL,
    NEO_LOCAL,
    cloud_state,
)


def test_local_state() -> None:
    """The local state of firmware 49 has every field."""
    state = parse_local_state(BIROU_LOCAL)

    assert state.on
    assert (state.input_speed, state.output_speed, state.max_speed) == (2, 2, 6)
    assert state.auto_plus and not state.auto
    assert state.night is False and state.boost is False
    assert state.brightness == 5
    assert (state.co2eq, state.tvoc, state.humidity, state.atm) == (439, 206, 84, 756)
    assert (state.inside_t_in, state.inside_t_out, state.outside_t) == (12.2, 10.2, 7.3)


def test_local_state_of_old_firmware() -> None:
    """Firmware 47 does not report the night and boost modes."""
    state = parse_local_state(MIC_LOCAL)

    assert state.night is None and state.boost is None
    assert state.auto and state.input_speed == 2


def test_local_state_bound() -> None:
    """In bound mode both motors follow the bounded fan."""
    state = parse_local_state(
        BIROU_LOCAL | {"bound": True, "bounded": {"speed": 4, "is_on": True, "max_speed": 60}}
    )

    assert state.bound
    assert (state.input_speed, state.output_speed) == (4, 4)


def test_local_state_stopped_fan() -> None:
    """A stopped fan has speed 0, and the device is off when both are stopped."""
    stopped = {"speed": 3, "is_on": False, "max_speed": 60}

    state = parse_local_state(BIROU_LOCAL | {"extract": stopped})
    assert state.on and (state.input_speed, state.output_speed) == (2, 0)

    assert not parse_local_state(BIROU_LOCAL | {"extract": stopped, "supply": stopped}).on


def test_cloud_state() -> None:
    """The cloud state decodes to what the cloud reports as plain attributes."""
    state = parse_cloud_state(BIROU_CLOUD)

    assert state.on
    assert (state.input_speed, state.output_speed) == (2, 2)
    assert state.auto_plus and not state.auto and not state.night
    assert state.brightness == 5
    assert (state.co2eq, state.tvoc, state.humidity, state.atm) == (474, 203, 70, 748)
    assert (state.inside_t_in, state.inside_t_out, state.outside_t) == (17.1, 15.6, 11.8)

    state = parse_cloud_state(MIC_CLOUD)
    assert state.auto and state.brightness == 6
    assert (state.co2eq, state.tvoc, state.atm) == (417, 431, 755)


# Where the sensor values of a state block are, two bytes each.
VALUES = {"inside_t_out": 39, "outside_t": 42, "inside_t_in": 45, "co2eq": 52, "tvoc": 54, "atm": 68}


def with_values(raw: str, **values: int) -> str:
    """Return a cloud state with some sensor values replaced, as they are sent."""
    state = bytearray.fromhex(raw)
    for name, value in values.items():
        state[VALUES[name] : VALUES[name] + 2] = value.to_bytes(2, "big")
    return state.hex()


def test_cloud_state_without_sensor_values() -> None:
    """A value the device does not have is unknown, not a number."""
    state = bytearray.fromhex(with_values(BIROU_CLOUD, **dict.fromkeys(VALUES, 0)))
    state[51] = 0
    state = parse_cloud_state(state.hex())

    assert (state.co2eq, state.tvoc, state.humidity, state.atm) == (None, None, None, None)
    assert (state.inside_t_in, state.inside_t_out, state.outside_t) == (None, None, None)
    # The rest of the state is there.
    assert state.on and state.auto_plus and state.brightness == 5


def test_cloud_state_one_value_missing() -> None:
    """A missing value leaves the others as they are."""
    state = parse_cloud_state(with_values(BIROU_CLOUD, co2eq=0))

    assert (state.co2eq, state.tvoc, state.humidity, state.atm) == (None, 203, 70, 748)
    assert (state.inside_t_in, state.inside_t_out, state.outside_t) == (17.1, 15.6, 11.8)


def test_cloud_state_value_ranges() -> None:
    """Zero is a value when the device says so; the sign of a temperature is a bit."""
    state = parse_cloud_state(
        with_values(BIROU_CLOUD, tvoc=0x8000, co2eq=0xFFF7, outside_t=0xC033, inside_t_in=0x8100)
    )

    assert (state.tvoc, state.co2eq) == (0, 32759)
    assert (state.outside_t, state.inside_t_in) == (-5.1, 25.6)


def test_local_state_optional_fields() -> None:
    """A device leaves out the modes it does not have, and adds the probes it has."""
    state = parse_local_state(BIROU_LOCAL)
    assert state.auto_plus is True and state.inside_t_2 is None

    other = {key: value for key, value in BIROU_LOCAL.items() if key != "auto_plus"}
    state = parse_local_state(other | {"inside_temperature_2": 201})
    assert state.auto_plus is None and state.inside_t_2 == 20.1


def test_local_state_without_brightness() -> None:
    """An answer without the brightness is still a state."""
    other = {key: value for key, value in BIROU_LOCAL.items() if key != "brightness"}
    state = parse_local_state(other)
    assert state.brightness is None and state.co2eq == 439


def test_local_state_of_a_neo() -> None:
    """A Prana Neo reports the positions of its two modes, and no boost."""
    state = parse_local_state(NEO_LOCAL | {"fresh_air_position": 2})
    assert (state.fresh_air_position, state.extract_position) == (2, 0)
    assert state.boost is None and state.max_speed == 7

    state = parse_local_state(BIROU_LOCAL)
    assert state.fresh_air_position is None and state.extract_position is None


def test_cloud_state_display_off() -> None:
    """Brightness 0 is a display that is off."""
    assert parse_cloud_state(cloud_state(BIROU_CLOUD, brightness=0)).brightness == 0


@pytest.mark.parametrize("raw", ["", "C001", "not hex", None])
def test_unexpected_cloud_state(raw) -> None:
    """A state of another layout is an error, not a crash or a wrong state."""
    with pytest.raises(PranaStateError):
        parse_cloud_state(raw)


@pytest.mark.parametrize("data", [None, [], {}, {"bound": False, "supply": {}}])
def test_unexpected_local_state(data) -> None:
    """A local payload without the fans is an error."""
    with pytest.raises(PranaStateError):
        parse_local_state(data)


@pytest.mark.parametrize(
    "supply",
    [
        {"speed": 2, "is_on": True, "max_speed": 10**12},
        {"speed": 2, "is_on": True, "max_speed": -60},
        {"speed": 10**12, "is_on": True, "max_speed": 60},
        {"speed": float("inf"), "is_on": True, "max_speed": 60},
        {"speed": [2], "is_on": True, "max_speed": 60},
    ],
)
def test_local_state_with_impossible_speeds(supply) -> None:
    """A speed no device has is an error: the speeds decide what entities offer."""
    with pytest.raises(PranaStateError):
        parse_local_state(BIROU_LOCAL | {"supply": supply})


def test_local_state_with_values_that_are_no_readings() -> None:
    """Anything can answer on the network: what is not a reading is unknown."""
    state = parse_local_state(
        BIROU_LOCAL
        | {
            "co2": "many",
            "voc": [1],
            "humidity": 250,
            "air_pressure": {"mmHg": 756},
            "inside_temperature": 10**9,
            "outside_temperature": True,
            "brightness": 99,
            "fresh_air_position": 10**9,
        }
    )
    assert (state.co2eq, state.tvoc, state.humidity, state.atm) == (None,) * 4
    assert (state.inside_t_in, state.outside_t) == (None, None)
    assert state.brightness is None and state.fresh_air_position is None
    # The rest of the answer stands.
    assert state.inside_t_out == 10.2 and state.input_speed == 2
