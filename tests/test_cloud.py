"""Test what the cloud has of a device: an old state, and what only it tells."""

from homeassistant.helpers import entity_registry as er

from .conftest import BIROU_ID, MIC_CLOUD, MIC_ID, cloud_state, state_of


async def test_old_cloud_state_shows_no_readings(hass, cloud, socket, setup) -> None:
    """The cloud can have a state that is hours old: its readings are not shown."""
    cloud.add(MIC_ID, "Dormitor mic", MIC_CLOUD)
    cloud.age = 3600

    await setup.start()

    assert state_of(hass, "sensor.dormitor_mic_connection") == "cloud"
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "unknown"
    assert state_of(hass, "sensor.dormitor_mic_humidity") == "unknown"
    assert state_of(hass, "sensor.dormitor_mic_inside_temperature_in") == "unknown"
    # What the device does is the last that is known of it.
    climate = hass.states.get("climate.dormitor_mic")
    assert (climate.state, climate.attributes["preset_mode"]) == ("fan_only", "auto")
    assert climate.attributes["fan_mode"] == "2"
    assert state_of(hass, "number.dormitor_mic_display_brightness") == "6"
    # A probe the device does not have.
    assert hass.states.get("sensor.dormitor_mic_inside_temperature_2") is None

    # The readings of a state the device reports now are shown.
    socket.push(MIC_ID, cloud_state(MIC_CLOUD, co2_low=0xB0))
    await setup.settle()
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "432"
    assert state_of(hass, "sensor.dormitor_mic_humidity") != "unknown"

    # One that comes late is as old as the device reported it.
    socket.push(MIC_ID, cloud_state(MIC_CLOUD, co2_low=0xC0), age=3600)
    await setup.settle()
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "432"


async def test_cloud_reading_is_shown_for_five_minutes(hass, cloud, socket, setup) -> None:
    """A reading counts from when the device reported it."""
    cloud.add(MIC_ID, "Dormitor mic", MIC_CLOUD)
    cloud.age = 200

    await setup.start()
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "417"

    await setup.wait(60)
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "417"
    await setup.wait(60)
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "unknown"


async def test_fourth_temperature(hass, cloud, setup) -> None:
    """A device with a fourth probe gets a sensor for it, without the local API."""
    state = bytearray.fromhex(MIC_CLOUD)
    state[48:50] = (0x8000 | 215).to_bytes(2, "big")
    cloud.add(MIC_ID, "Dormitor mic", state.hex())

    entry = await setup.start()

    assert state_of(hass, "sensor.dormitor_mic_inside_temperature_2") == "21.5"
    # Remembered: the sensor is there the next time, whatever the state then.
    assert entry.data["devices"][0]["inside_t_2"] is True


async def test_wifi_signal_and_filter_state(hass, birou, cloud, setup) -> None:
    """What only the cloud tells is asked for at the start and once an hour."""
    cloud.devices[BIROU_ID] |= {"wifi_rssi": "-37", "filterState": "5"}

    await setup.start()

    assert state_of(hass, "sensor.birou_connection") == "local"
    assert state_of(hass, "sensor.birou_wi_fi_signal") == "-37"
    # Its meaning is not known: it is there for who enables it.
    filter_state = er.async_get(hass).async_get("sensor.birou_filter_state")
    assert filter_state.disabled_by is er.RegistryEntryDisabler.INTEGRATION

    requests = cloud.state_requests
    cloud.devices[BIROU_ID]["wifi_rssi"] = "-52"
    await setup.wait(600)
    assert cloud.state_requests == requests
    await setup.wait(3600)
    await setup.wait(10)
    assert cloud.state_requests == requests + 1
    assert state_of(hass, "sensor.birou_wi_fi_signal") == "-52"

    # The cloud not answering changes nothing.
    cloud.online = False
    await setup.wait(3600)
    await setup.wait(10)
    assert state_of(hass, "sensor.birou_wi_fi_signal") == "-52"
    assert state_of(hass, "sensor.birou_connection") == "local"
