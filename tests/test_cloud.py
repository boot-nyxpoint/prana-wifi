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


async def test_wifi_signal_and_filter_contamination(hass, birou, cloud, setup) -> None:
    """What only the cloud tells is asked for at the start and once an hour."""
    cloud.devices[BIROU_ID] |= {"wifi_rssi": "-37", "filterState": "5"}

    await setup.start()

    assert state_of(hass, "sensor.birou_connection") == "local"
    assert state_of(hass, "sensor.birou_wi_fi_signal") == "-37"
    contamination = hass.states.get("sensor.birou_filter_contamination")
    assert (contamination.state, contamination.attributes["unit_of_measurement"]) == (
        "5",
        "%",
    )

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


async def test_contaminated_filter_is_a_problem(hass, birou, cloud, setup) -> None:
    """A filter above 80 % is a problem, which Home Assistant lists as maintenance."""
    cloud.devices[BIROU_ID] |= {"filterState": "80"}

    await setup.start()

    problem = hass.states.get("binary_sensor.birou_filter")
    assert (problem.state, problem.attributes["device_class"]) == ("off", "problem")

    cloud.devices[BIROU_ID]["filterState"] = "81"
    await setup.wait(3600)
    await setup.wait(10)
    assert state_of(hass, "binary_sensor.birou_filter") == "on"

    # Not a contamination: nothing is known of the filter.
    cloud.devices[BIROU_ID]["filterState"] = "250"
    await setup.wait(3600)
    await setup.wait(10)
    assert state_of(hass, "binary_sensor.birou_filter") == "unknown"


async def test_filter_number_of_earlier_versions_is_removed(hass, birou, setup) -> None:
    """The filter was a number without a meaning at first; that entity goes."""
    registry = er.async_get(hass)
    old = registry.async_get_or_create(
        "sensor",
        "prana_wifi",
        f"entry_{BIROU_ID}_filter_state",
        suggested_object_id="birou_filter_state",
    )

    await setup.start(entry_id="entry")

    assert registry.async_get(old.entity_id) is None
    assert hass.states.get("sensor.birou_filter_contamination") is not None


READINGS = {
    "co2": "467",
    "voc": "35",
    "humidity": "61",
    "pressure": "759",
    "temperature_1": "19.7",
    "temperature_2": "10.6",
    "temperature_3": "19.6",
}


async def test_readings_the_device_sends_every_minute(hass, cloud, socket, setup) -> None:
    """The sensors of a device on the cloud show what it sends every minute."""
    cloud.add(MIC_ID, "Dormitor mic", MIC_CLOUD)
    cloud.age = 3600

    await setup.start()
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "unknown"
    assert socket.readings_subscribed == {MIC_ID}

    socket.push_readings(MIC_ID, **READINGS)
    await setup.settle()
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "467"
    assert state_of(hass, "sensor.dormitor_mic_tvoc") == "35"
    assert state_of(hass, "sensor.dormitor_mic_humidity") == "61"
    assert state_of(hass, "sensor.dormitor_mic_inside_temperature_in") == "19.6"
    assert state_of(hass, "sensor.dormitor_mic_inside_temperature_out") == "19.7"
    assert state_of(hass, "sensor.dormitor_mic_outside_temperature") == "10.6"
    assert state_of(hass, "sensor.dormitor_mic_atmospheric_pressure") != "unknown"
    # What the device does still comes from its state.
    assert hass.states.get("climate.dormitor_mic").attributes["preset_mode"] == "auto"
    assert hass.states.get("climate.dormitor_mic").attributes["fan_mode"] == "2"

    socket.push_readings(MIC_ID, co2="512", temperature_2="-3.5")
    await setup.settle()
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "512"
    assert state_of(hass, "sensor.dormitor_mic_outside_temperature") == "-3.5"
    assert state_of(hass, "sensor.dormitor_mic_humidity") == "61"

    # They are pushed, not asked for.
    await setup.wait(60)
    assert cloud.telemetry_requests == 0

    # A device that stops sending them has no readings after 5 minutes.
    for _ in range(5):
        await setup.wait(60)
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "unknown"
    assert state_of(hass, "sensor.dormitor_mic_humidity") == "unknown"
    assert state_of(hass, "climate.dormitor_mic") == "fan_only"


async def test_reading_of_a_sensor_the_device_does_not_have(
    hass, cloud, socket, setup
) -> None:
    """The cloud has a number for every reading; the state tells the sensors there are."""
    state = bytearray.fromhex(MIC_CLOUD)
    state[52:54] = b"\0\0"
    cloud.add(MIC_ID, "Dormitor mic", state.hex())
    cloud.age = 100
    await setup.start()

    socket.push_readings(MIC_ID, **READINGS | {"co2": "0"})
    await setup.settle()

    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "unknown"
    assert state_of(hass, "sensor.dormitor_mic_humidity") == "61"


async def test_readings_are_polled_while_the_cloud_does_not_push(
    hass, cloud, socket, setup
) -> None:
    """Without the connection that pushes them, the readings are asked for every minute."""
    socket.available = False
    cloud.add(MIC_ID, "Dormitor mic", MIC_CLOUD)
    cloud.age = 100
    cloud.devices[MIC_ID]["telemetry"] = dict(READINGS)
    await setup.start()
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "467"

    cloud.devices[MIC_ID]["telemetry"]["co2"] = "530"
    await setup.wait(60)
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "530"
    assert cloud.telemetry_requests == 2


async def test_no_cloud_readings_for_a_device_reached_locally(
    hass, mic, cloud, socket, setup
) -> None:
    """Firmware 47 needs the cloud for two of its modes, not for its sensors."""
    cloud.devices[MIC_ID]["telemetry"] = dict(READINGS)

    await setup.start()
    await setup.wait(10)

    assert state_of(hass, "sensor.dormitor_mic_connection") == "local"
    assert socket.subscribed == {MIC_ID}
    assert socket.readings_subscribed == set()
    assert cloud.telemetry_requests == 0
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "406"
