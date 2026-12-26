"""Test a Prana Neo, which answers like the device simulator of Prana."""

import pytest

from homeassistant.exceptions import HomeAssistantError

from .conftest import call, state_of


async def test_neo_entities(hass, neo, socket, setup) -> None:
    """A Prana Neo has its own modes and names, and no boost or heater."""
    entry = await setup.start()
    await setup.wait(10)

    assert entry.data["devices"][0]["neo"] is True
    assert state_of(hass, "sensor.neo_connection") == "local"
    # Nothing is missing from the local state: the cloud is left alone.
    assert socket.connections == 0

    climate = hass.states.get("climate.neo")
    assert climate.state == "fan_only"
    assert climate.attributes["preset_modes"] == ["auto", "auto_plus", "night"]
    assert climate.attributes["fan_modes"] == ["0", "1", "2", "3", "4", "5", "6", "7"]
    assert hass.states.get("switch.neo_boost_mode") is None
    assert hass.states.get("switch.neo_heating_mode") is None
    assert hass.states.get("switch.neo_auto_mode") is None
    assert state_of(hass, "switch.neo_auto_turbo_mode") == "off"
    assert state_of(hass, "switch.neo_auto_comfort_mode") == "off"
    assert state_of(hass, "switch.neo_night_mode") == "off"

    assert state_of(hass, "sensor.neo_supply_air_temperature") == "21.7"
    assert state_of(hass, "sensor.neo_extract_air_temperature") == "23.1"
    assert state_of(hass, "sensor.neo_humidity") == "48"
    # Probes it does not report.
    assert hass.states.get("sensor.neo_outside_temperature") is None
    assert hass.states.get("sensor.neo_atmospheric_pressure") is None

    assert state_of(hass, "number.neo_fresh_air_mode") == "0"
    assert state_of(hass, "number.neo_extract_mode") == "0"
    assert hass.states.get("number.neo_fresh_air_mode").attributes["max"] == 3


async def test_regular_device_is_not_a_neo(hass, birou, setup) -> None:
    """A device of another model keeps its entities."""
    entry = await setup.start()

    assert entry.data["devices"][0]["neo"] is False
    assert state_of(hass, "switch.birou_boost_mode") == "off"
    assert state_of(hass, "switch.birou_auto_mode") == "off"
    assert hass.states.get("number.birou_fresh_air_mode") is None
    assert hass.states.get("sensor.birou_inside_temperature_in") is not None


async def test_neo_fresh_air_and_extract(hass, neo, setup) -> None:
    """The two modes of a Prana Neo are set by their position; one ends the other."""
    await setup.start()

    await call(hass, "number.set_value", "number.neo_fresh_air_mode", value=2)
    assert neo.commands == [("/setPosition", {"positionType": "fresh_air", "value": 2})]
    assert state_of(hass, "number.neo_fresh_air_mode") == "2"
    # The supply motor runs above the highest speed there is to set.
    assert state_of(hass, "number.neo_input_speed") == "7"
    assert state_of(hass, "number.neo_output_speed") == "0"

    await call(hass, "number.set_value", "number.neo_extract_mode", value=3)
    assert state_of(hass, "number.neo_fresh_air_mode") == "0"
    assert state_of(hass, "number.neo_extract_mode") == "3"
    assert state_of(hass, "number.neo_input_speed") == "0"

    await call(hass, "number.set_value", "number.neo_extract_mode", value=0)
    assert neo.commands[-1] == ("/setPosition", {"positionType": "extract", "value": 0})
    assert state_of(hass, "number.neo_extract_mode") == "0"
    assert state_of(hass, "number.neo_input_speed") == "3"


async def test_neo_modes_need_the_local_api(hass, neo, setup) -> None:
    """Nothing but the local API can set the two modes."""
    await setup.start()

    neo.accept_commands = False
    with pytest.raises(HomeAssistantError, match="local network"):
        await call(hass, "number.set_value", "number.neo_fresh_air_mode", value=1)
    assert state_of(hass, "number.neo_fresh_air_mode") == "0"


async def test_neo_firmware_without_the_modes(hass, neo, setup) -> None:
    """Firmware that does not report the two modes cannot set them."""
    del neo.state["fresh_air_position"]
    del neo.state["extract_position"]
    await setup.start()

    assert state_of(hass, "number.neo_fresh_air_mode") == "unavailable"
    assert state_of(hass, "number.neo_extract_mode") == "unavailable"
    assert state_of(hass, "switch.neo_auto_turbo_mode") == "off"


async def test_neo_turned_off_in_fresh_air_mode(hass, neo, setup) -> None:
    """A mode stops one motor by itself: it ends before the motors are turned off."""
    neo.state["bound"] = False
    await setup.start()
    await call(hass, "number.set_value", "number.neo_fresh_air_mode", value=2)
    neo.commands.clear()

    await call(hass, "switch.turn_off", "switch.neo_power")
    assert neo.commands == [
        ("/setPosition", {"positionType": "fresh_air", "value": 0}),
        ("/setSpeedIsOn", {"value": False, "fanType": "supply"}),
        ("/setSpeedIsOn", {"value": False, "fanType": "extract"}),
    ]
    assert state_of(hass, "climate.neo") == "off"


async def test_neo_speed_ends_a_mode(hass, neo, setup) -> None:
    """A speed is for the motors as they are without the mode."""
    await setup.start()
    await call(hass, "number.set_value", "number.neo_extract_mode", value=1)
    neo.commands.clear()

    await call(hass, "number.set_value", "number.neo_input_speed", value=5)
    assert neo.commands == [
        ("/setPosition", {"positionType": "extract", "value": 0}),
        ("/setSpeed", {"speed": 50, "fanType": "bounded"}),
    ]
    assert state_of(hass, "number.neo_extract_mode") == "0"
    assert state_of(hass, "number.neo_input_speed") == "5"
    assert state_of(hass, "number.neo_output_speed") == "5"


async def test_neo_night_returns_to_fresh_air(hass, neo, setup) -> None:
    """Night ends the Fresh air mode, which comes back when night is turned off."""
    await setup.start()
    await call(hass, "number.set_value", "number.neo_fresh_air_mode", value=2)

    await call(hass, "switch.turn_on", "switch.neo_night_mode")
    assert state_of(hass, "switch.neo_night_mode") == "on"
    assert state_of(hass, "number.neo_fresh_air_mode") == "0"

    neo.commands.clear()
    await call(hass, "switch.turn_off", "switch.neo_night_mode")
    assert neo.commands == [("/setPosition", {"positionType": "fresh_air", "value": 2})]
    assert state_of(hass, "switch.neo_night_mode") == "off"
    assert state_of(hass, "number.neo_fresh_air_mode") == "2"
