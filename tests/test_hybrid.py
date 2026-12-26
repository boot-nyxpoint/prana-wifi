"""Test the choice between the local API and the cloud."""

from aiohttp import ClientConnectionError
import pytest

from homeassistant.const import UnitOfPressure
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.util.unit_conversion import PressureConverter

from custom_components.prana_wifi.const import DOMAIN

from .conftest import (
    BIROU_CLOUD,
    BIROU_HOST,
    BIROU_ID,
    BIROU_MAC,
    MIC_CLOUD,
    MIC_HOST,
    MIC_ID,
    MIC_LOCAL,
    FakeDevice,
    call,
    cloud_state,
    state_of,
)


async def test_local_device_leaves_the_cloud_alone(hass, birou, cloud, socket, setup) -> None:
    """A device with a complete local API is read locally only."""
    entry = await setup.start()

    assert state_of(hass, "sensor.birou_connection") == "local"
    assert state_of(hass, "sensor.birou_co2_equivalent") == "439"
    assert state_of(hass, "sensor.birou_inside_temperature_in") == "12.2"
    climate = hass.states.get("climate.birou")
    assert climate.state == "fan_only"
    assert climate.attributes["preset_mode"] == "auto_plus"
    assert climate.attributes["current_temperature"] == 12.2
    assert hass.states.get("sensor.birou_co2_equivalent").attributes["unit_of_measurement"] == "ppm"
    assert hass.states.get("sensor.birou_tvoc").attributes["unit_of_measurement"] == "ppb"
    # The device has 6 speeds, one more than the cloud can set.
    assert climate.attributes["fan_modes"] == ["0", "1", "2", "3", "4", "5", "6"]
    assert hass.states.get("number.birou_input_speed").attributes["max"] == 6

    # The device reports mmHg.
    pressure = hass.states.get("sensor.birou_atmospheric_pressure")
    assert float(pressure.state) == pytest.approx(
        PressureConverter.convert(
            756, UnitOfPressure.MMHG, pressure.attributes["unit_of_measurement"]
        ),
        abs=0.1,
    )

    await setup.wait(10)
    await setup.wait(10)
    assert birou.polls == 3
    assert cloud.state_requests == 1  # at setup, for the MAC and firmware
    assert socket.connections == 0
    assert entry.data["devices"][0] | {"mac": BIROU_MAC, "fw_version": "49"} == (
        entry.data["devices"][0]
    )


async def test_falls_back_to_cloud_and_recovers(hass, birou, cloud, socket, setup) -> None:
    """The cloud takes over after 3 failed polls, until the device answers again."""
    await setup.start()

    birou.online = False
    await setup.wait(10)
    await setup.wait(10)
    assert state_of(hass, "sensor.birou_connection") == "local"
    assert state_of(hass, "sensor.birou_co2_equivalent") == "439"

    await setup.wait(10)
    assert state_of(hass, "sensor.birou_connection") == "cloud"
    assert state_of(hass, "sensor.birou_co2_equivalent") == "474"
    assert socket.subscribed == {BIROU_ID}

    # The cloud pushes its updates, it is not polled.
    requests = cloud.state_requests
    socket.push(BIROU_ID, cloud_state(BIROU_CLOUD, co2_low=0xDB))
    await setup.settle()
    assert state_of(hass, "sensor.birou_co2_equivalent") == "475"
    await setup.wait(60)
    assert state_of(hass, "sensor.birou_connection") == "cloud"
    assert cloud.state_requests == requests

    birou.online = True
    await setup.wait(60)
    assert state_of(hass, "sensor.birou_connection") == "local"
    assert state_of(hass, "sensor.birou_co2_equivalent") == "439"
    assert not socket.open


async def test_commands_in_cloud_mode(hass, birou, cloud, setup) -> None:
    """Commands go through the cloud while the device is unreachable locally."""
    await setup.start()
    birou.online = False
    for _ in range(3):
        await setup.wait(10)

    await call(hass, "climate.set_fan_mode", "climate.birou", fan_mode="3")
    assert cloud.buttons == [(BIROU_ID, 53)]
    assert hass.states.get("climate.birou").attributes["fan_mode"] == "3"

    # The cloud sets every speed the device has.
    await call(hass, "climate.set_fan_mode", "climate.birou", fan_mode="6")
    assert cloud.buttons == [(BIROU_ID, 53), (BIROU_ID, 56)]
    assert hass.states.get("climate.birou").attributes["fan_mode"] == "6"


async def test_old_firmware_night_mode_through_cloud(hass, mic, cloud, socket, setup) -> None:
    """What old firmware does not report locally is read and set through the cloud."""
    await setup.start()

    assert state_of(hass, "sensor.dormitor_mic_connection") == "local"
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "406"
    assert state_of(hass, "switch.dormitor_mic_night_mode") == "on"
    assert socket.subscribed == {MIC_ID}

    # Night at the lowest speed of an automatic mode is the doing of the device.
    with pytest.raises(HomeAssistantError):
        await call(hass, "switch.turn_off", "switch.dormitor_mic_night_mode")
    assert cloud.buttons == []
    assert state_of(hass, "switch.dormitor_mic_night_mode") == "on"

    # The button of night does not end it; a speed does.
    mic.state["auto"] = False
    await setup.wait(10)
    await call(hass, "switch.turn_off", "switch.dormitor_mic_night_mode")
    assert cloud.buttons == [(MIC_ID, 51)]
    assert mic.commands == []
    await setup.wait(10)
    assert state_of(hass, "switch.dormitor_mic_night_mode") == "off"

    # Nothing is sent for a mode that is off already.
    await call(hass, "switch.turn_off", "switch.dormitor_mic_night_mode")
    assert cloud.buttons == [(MIC_ID, 51)]

    socket.push(MIC_ID, cloud_state(MIC_CLOUD, night=1))
    await setup.settle()
    assert state_of(hass, "switch.dormitor_mic_night_mode") == "on"

    # Modes the firmware knows are set locally.
    await call(hass, "switch.turn_on", "switch.dormitor_mic_heating_mode")
    assert mic.commands == [("/setSwitch", {"switchType": "heater", "value": True})]
    assert cloud.buttons == [(MIC_ID, 51)]
    assert state_of(hass, "switch.dormitor_mic_heating_mode") == "on"


async def test_local_speed_commands(hass, birou, cloud, setup) -> None:
    """Speeds are set on both fans, or on the bounded fan in bound mode."""
    await setup.start()

    await call(hass, "climate.set_fan_mode", "climate.birou", fan_mode="6")
    assert birou.commands == [
        ("/setSpeed", {"speed": 60, "fanType": "supply"}),
        ("/setSpeed", {"speed": 60, "fanType": "extract"}),
    ]
    assert hass.states.get("climate.birou").attributes["fan_mode"] == "6"

    birou.commands.clear()
    await call(hass, "number.set_value", "number.birou_output_speed", value=0)
    assert birou.commands == [("/setSpeedIsOn", {"value": False, "fanType": "extract"})]
    assert state_of(hass, "number.birou_output_speed") == "0"
    assert state_of(hass, "switch.birou_power") == "on"

    # A stopped fan is started before its speed is set.
    birou.commands.clear()
    await call(hass, "number.set_value", "number.birou_output_speed", value=2)
    assert birou.commands == [
        ("/setSpeedIsOn", {"value": True, "fanType": "extract"}),
        ("/setSpeed", {"speed": 20, "fanType": "extract"}),
    ]

    birou.state["bound"] = True
    await setup.wait(10)
    birou.commands.clear()
    await call(hass, "number.set_value", "number.birou_input_speed", value=3)
    await call(hass, "switch.turn_off", "switch.birou_power")
    assert birou.commands == [
        ("/setSpeed", {"speed": 30, "fanType": "bounded"}),
        ("/setSpeedIsOn", {"value": False, "fanType": "bounded"}),
    ]
    assert state_of(hass, "climate.birou") == "off"
    assert cloud.buttons == []


async def test_power_off_in_automatic_mode(hass, birou, setup) -> None:
    """An automatic mode restarts the fans, so it is ended first and given back later."""
    await setup.start()
    assert hass.states.get("climate.birou").attributes["preset_mode"] == "auto_plus"

    await call(hass, "climate.turn_off", "climate.birou")
    assert birou.commands == [
        ("/setSwitch", {"switchType": "auto_plus", "value": False}),
        ("/setSpeedIsOn", {"value": False, "fanType": "supply"}),
        ("/setSpeedIsOn", {"value": False, "fanType": "extract"}),
    ]
    assert state_of(hass, "climate.birou") == "off"
    await setup.wait(10)
    assert state_of(hass, "climate.birou") == "off"

    # Nothing is sent to a device that is off already.
    birou.commands.clear()
    await call(hass, "switch.turn_off", "switch.birou_power")
    assert birou.commands == []

    await call(hass, "climate.turn_on", "climate.birou")
    assert birou.commands == [
        ("/setSpeedIsOn", {"value": True, "fanType": "supply"}),
        ("/setSpeedIsOn", {"value": True, "fanType": "extract"}),
        ("/setSwitch", {"switchType": "auto_plus", "value": True}),
    ]
    assert state_of(hass, "climate.birou") == "fan_only"
    assert hass.states.get("climate.birou").attributes["preset_mode"] == "auto_plus"


async def test_reading_missing_for_a_moment_keeps_its_value(hass, birou, setup) -> None:
    """A reading the device leaves out of an answer is not unknown at once."""
    await setup.start()
    assert state_of(hass, "sensor.birou_humidity") == "84"

    humidity = birou.state.pop("humidity")
    await setup.wait(10)
    assert state_of(hass, "sensor.birou_humidity") == "84"
    # The readings that are there are the new ones.
    birou.state["co2"] = 450
    await setup.wait(10)
    assert state_of(hass, "sensor.birou_co2_equivalent") == "450"
    assert state_of(hass, "sensor.birou_humidity") == "84"

    # Not for good: a sensor that stopped reporting is unknown after 5 minutes.
    for _ in range(30):
        await setup.wait(10)
    assert state_of(hass, "sensor.birou_humidity") == "unknown"

    birou.state["humidity"] = humidity + 1
    await setup.wait(10)
    assert state_of(hass, "sensor.birou_humidity") == "85"


async def test_answer_without_brightness_is_not_lost(hass, birou, setup) -> None:
    """The brightness can be missing from an answer like a reading."""
    await setup.start()

    del birou.state["brightness"]
    birou.state["co2"] = 450
    await setup.wait(10)
    assert state_of(hass, "sensor.birou_co2_equivalent") == "450"
    assert state_of(hass, "number.birou_display_brightness") == "5"


async def test_boost_replaces_automatic_mode_and_gives_it_back(hass, birou, cloud, setup) -> None:
    """Boost needs the automatic mode off, which returns when boost is turned off."""
    await setup.start()

    await call(hass, "climate.set_preset_mode", "climate.birou", preset_mode="boost")
    assert birou.commands == [
        ("/setSwitch", {"switchType": "auto_plus", "value": False}),
        ("/setSwitch", {"switchType": "boost", "value": True}),
    ]
    await setup.wait(10)
    assert state_of(hass, "switch.birou_boost_mode") == "on"
    assert state_of(hass, "switch.birou_auto_mode_2") == "off"
    assert hass.states.get("climate.birou").attributes["fan_mode"] == "6"

    # The device ignores boost being turned off; the automatic mode ends it.
    birou.commands.clear()
    await call(hass, "switch.turn_off", "switch.birou_boost_mode")
    assert birou.commands == [("/setSwitch", {"switchType": "auto_plus", "value": True})]
    assert state_of(hass, "switch.birou_boost_mode") == "off"
    assert state_of(hass, "switch.birou_auto_mode_2") == "on"
    assert hass.states.get("climate.birou").attributes["fan_mode"] == "2"
    assert cloud.buttons == []


async def test_boost_returns_to_manual_speeds(hass, birou, setup) -> None:
    """Without an automatic mode, turning boost off sets the speeds from before."""
    birou.state["auto_plus"] = False
    birou.state["extract"]["speed"] = 1
    await setup.start()

    await call(hass, "switch.turn_on", "switch.birou_boost_mode")
    assert birou.commands == [("/setSwitch", {"switchType": "boost", "value": True})]
    assert state_of(hass, "number.birou_input_speed") == "6"

    birou.commands.clear()
    await call(hass, "switch.turn_off", "switch.birou_boost_mode")
    assert birou.commands == [
        ("/setSpeed", {"speed": 20, "fanType": "bounded"}),
        ("/setSwitch", {"switchType": "bound", "value": False}),
        ("/setSpeed", {"speed": 20, "fanType": "supply"}),
        ("/setSpeed", {"speed": 10, "fanType": "extract"}),
    ]
    assert state_of(hass, "switch.birou_boost_mode") == "off"
    assert state_of(hass, "number.birou_input_speed") == "2"
    assert state_of(hass, "number.birou_output_speed") == "1"


async def test_mode_set_on_the_device_already_is_not_sent(hass, birou, setup) -> None:
    """The firmware toggles the automatic modes, so only a change is sent."""
    await setup.start()
    birou.state["auto_plus"] = False  # turned off on the device since the last poll

    await call(hass, "switch.turn_off", "switch.birou_auto_mode_2")

    assert birou.commands == []
    assert state_of(hass, "switch.birou_auto_mode_2") == "off"


async def test_failed_local_command_goes_through_cloud(hass, birou, cloud, setup) -> None:
    """A command the device refuses is sent through the cloud."""
    await setup.start()
    birou.accept_commands = False

    await call(hass, "number.set_value", "number.birou_display_brightness", value=3)

    assert cloud.buttons == [(BIROU_ID, 113)]
    assert state_of(hass, "number.birou_display_brightness") == "3"


async def test_entities_follow_what_the_device_reports(hass, birou, setup) -> None:
    """Auto+ and the second inside probe exist only for devices that report them."""
    entry = await setup.start()
    registry = er.async_get(hass)
    auto_plus = f"{entry.entry_id}_{BIROU_ID}_auto_plus_on"
    assert registry.async_get_entity_id("switch", DOMAIN, auto_plus)
    assert hass.states.get("sensor.birou_inside_temperature_2") is None
    assert "auto_plus" in hass.states.get("climate.birou").attributes["preset_modes"]

    # Another firmware: a second probe, and no Auto+.
    assert await hass.config_entries.async_unload(entry.entry_id)
    del birou.state["auto_plus"]
    birou.state["inside_temperature_2"] = 201
    assert await hass.config_entries.async_setup(entry.entry_id)
    await setup.settle()
    assert registry.async_get_entity_id("switch", DOMAIN, auto_plus) is None
    assert state_of(hass, "sensor.birou_inside_temperature_2") == "20.1"
    assert "auto_plus" not in hass.states.get("climate.birou").attributes["preset_modes"]

    # The cloud does not tell, so what the device told is remembered.
    assert await hass.config_entries.async_unload(entry.entry_id)
    birou.online = False
    assert await hass.config_entries.async_setup(entry.entry_id)
    await setup.settle()
    assert state_of(hass, "sensor.birou_connection") == "cloud"
    assert registry.async_get_entity_id("switch", DOMAIN, auto_plus) is None
    assert state_of(hass, "sensor.birou_inside_temperature_2") == "unknown"


async def test_bound_switch(hass, birou, cloud, setup) -> None:
    """The fans can be bound, but not while an automatic mode sets the speeds."""
    await setup.start()

    with pytest.raises(HomeAssistantError):
        await call(hass, "switch.turn_on", "switch.birou_bound_mode")
    assert birou.commands == []

    await call(hass, "switch.turn_off", "switch.birou_auto_mode_2")
    birou.commands.clear()
    await call(hass, "switch.turn_on", "switch.birou_bound_mode")
    assert birou.commands == [("/setSwitch", {"switchType": "bound", "value": True})]
    assert state_of(hass, "switch.birou_bound_mode") == "on"

    await call(hass, "switch.turn_off", "switch.birou_bound_mode")
    assert state_of(hass, "switch.birou_bound_mode") == "off"
    assert cloud.buttons == []


async def test_bound_through_cloud(hass, cloud, setup) -> None:
    """The cloud has a button for binding the fans."""
    cloud.add(MIC_ID, "Dormitor mic", cloud_state(MIC_CLOUD, auto=0))
    await setup.start()

    await call(hass, "switch.turn_on", "switch.dormitor_mic_bound_mode")

    assert cloud.buttons == [(MIC_ID, 9)]
    assert state_of(hass, "switch.dormitor_mic_bound_mode") == "on"


async def test_display_off(hass, birou, cloud, setup) -> None:
    """Brightness 0 turns the display off, locally and through the cloud."""
    await setup.start()

    await call(hass, "number.set_value", "number.birou_display_brightness", value=0)
    assert birou.commands == [("/setBrightness", {"brightness": 0})]
    assert state_of(hass, "number.birou_display_brightness") == "0"

    birou.online = False
    for _ in range(3):
        await setup.wait(10)
    assert state_of(hass, "number.birou_display_brightness") == "5"
    await call(hass, "number.set_value", "number.birou_display_brightness", value=0)
    assert cloud.buttons == [(BIROU_ID, 110)]
    assert state_of(hass, "number.birou_display_brightness") == "0"


async def test_cloud_only_device(hass, cloud, socket, setup) -> None:
    """A device without local API gets its state pushed by the cloud."""
    cloud.add(MIC_ID, "Dormitor mic", MIC_CLOUD)

    await setup.start()

    assert state_of(hass, "sensor.dormitor_mic_connection") == "cloud"
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "417"
    climate = hass.states.get("climate.dormitor_mic")
    assert climate.attributes["fan_modes"] == ["0", "1", "2", "3", "4", "5"]
    assert climate.attributes["preset_mode"] == "auto"

    await setup.wait(60)
    await setup.wait(60)
    assert cloud.state_requests == 1
    assert socket.subscribed == {MIC_ID}

    await call(hass, "switch.turn_on", "switch.dormitor_mic_night_mode")
    assert cloud.buttons == [(MIC_ID, 6)]
    assert hass.states.get("climate.dormitor_mic").attributes["preset_mode"] == "night"


async def test_cloud_is_polled_when_it_does_not_push(hass, cloud, socket, setup) -> None:
    """Without the WebSocket the cloud state is polled once a minute."""
    socket.available = False
    cloud.add(MIC_ID, "Dormitor mic", MIC_CLOUD)
    await setup.start()

    cloud.devices[MIC_ID]["state"] = cloud_state(MIC_CLOUD, co2_low=0xA2)
    await setup.wait(60)

    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "418"


async def test_command_fails_when_nothing_is_reachable(hass, cloud, setup) -> None:
    """A command that cannot be delivered fails and leaves the state alone."""
    cloud.add(MIC_ID, "Dormitor mic", MIC_CLOUD)
    await setup.start()
    cloud.online = False

    with pytest.raises(HomeAssistantError):
        await call(hass, "switch.turn_on", "switch.dormitor_mic_heating_mode")

    assert state_of(hass, "switch.dormitor_mic_heating_mode") == "off"


async def test_starts_without_cloud(hass, birou, cloud, setup) -> None:
    """Once the devices are known, the cloud is not needed to start."""
    entry = await setup.start()
    assert await hass.config_entries.async_unload(entry.entry_id)

    cloud.online = False
    assert await hass.config_entries.async_setup(entry.entry_id)
    await setup.settle()

    assert state_of(hass, "sensor.birou_connection") == "local"
    assert state_of(hass, "sensor.birou_co2_equivalent") == "439"


async def test_local_api_retried_soon_after_failed_start(hass, birou, setup) -> None:
    """A device that misses the first poll starts on the cloud, but not for long."""
    birou.online = False
    await setup.start()
    assert state_of(hass, "sensor.birou_connection") == "cloud"
    assert state_of(hass, "sensor.birou_co2_equivalent") == "474"

    birou.online = True
    await setup.wait(10)

    assert state_of(hass, "sensor.birou_connection") == "local"


async def test_setup_waits_longer_for_devices_reached_locally_before(
    hass, birou, discovery, setup
) -> None:
    """A device known to answer locally is given more time to be found."""
    entry = await setup.start()
    assert discovery.waits == [({BIROU_MAC}, 3), (set(), 7)]

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await setup.settle()

    assert discovery.waits[2:] == [({BIROU_MAC}, 3), ({BIROU_MAC}, 7)]


async def test_device_found_after_setup(hass, birou, discovery, setup) -> None:
    """A device announced on the network later switches to its local API."""
    del discovery.hosts[BIROU_MAC]
    entry = await setup.start()
    assert state_of(hass, "sensor.birou_connection") == "cloud"
    assert entry.data["devices"][0]["local"] is False

    discovery.found(BIROU_MAC, BIROU_HOST)
    await setup.settle()

    assert state_of(hass, "sensor.birou_connection") == "local"
    assert state_of(hass, "sensor.birou_co2_equivalent") == "439"
    # Remembered for the next start, without setting up again for it.
    assert entry.data["devices"][0]["local"] is True
    assert len(discovery.waits) == 2


async def test_options_set_local_address(hass, aioclient_mock, birou, discovery, setup) -> None:
    """A device that is not discovered can be given an address, which is checked."""
    del discovery.hosts[BIROU_MAC]
    FakeDevice(aioclient_mock, MIC_HOST, MIC_LOCAL, "AABBCCDDEEFF")
    aioclient_mock.get("http://192.168.3.99/getState", exc=ClientConnectionError())
    entry = await setup.start()
    assert state_of(hass, "sensor.birou_connection") == "cloud"

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert flow["type"] is FlowResultType.FORM

    async def submit(host: str):
        return await hass.config_entries.options.async_configure(
            flow["flow_id"], {"connection": "auto", "Birou": host}
        )

    assert (await submit("192.168.3.99"))["errors"] == {"Birou": "cannot_connect"}
    assert (await submit(MIC_HOST))["errors"] == {"Birou": "wrong_device"}
    assert (await submit(BIROU_HOST))["type"] is FlowResultType.CREATE_ENTRY
    await setup.settle()

    assert entry.options == {"hosts": {BIROU_ID: BIROU_HOST}, "connection": "auto"}
    assert state_of(hass, "sensor.birou_connection") == "local"
