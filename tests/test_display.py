"""Test the select of what the display of a device shows."""

import asyncio
from datetime import timedelta

import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from homeassistant.const import CONF_ADDRESS, CONF_NAME

from custom_components.prana_wifi.state import parse_cloud_state

from .conftest import (
    BIROU_CLOUD,
    BIROU_ID,
    MIC_CLOUD,
    MIC_ID,
    FakeBle,
    call,
    cloud_state,
    state_of,
)

BIROU_BLE = "B0:B2:1C:CF:7D:D6"
MIC_BLE = "48:E7:29:36:58:12"
OTHER_BLE = "48:E7:29:00:00:02"


@pytest.mark.parametrize(
    ("raw", "display"),
    [
        # A block that ends before the display item.
        (BIROU_CLOUD, None),
        (cloud_state(BIROU_CLOUD, display=0), "fan_speed"),
        (cloud_state(BIROU_CLOUD, display=7), "pressure"),
        # An item the select does not offer.
        (cloud_state(BIROU_CLOUD, display=6), None),
    ],
)
def test_state_display(raw: str, display: str | None) -> None:
    """The display item is read from longer state blocks."""
    assert parse_cloud_state(raw).display == display


async def test_display_over_bluetooth(hass, ble, setup) -> None:
    """The display item is read and set over Bluetooth."""
    device = ble[OTHER_BLE] = FakeBle(BIROU_CLOUD)
    await setup.start(unique_id=OTHER_BLE, data={CONF_ADDRESS: OTHER_BLE, CONF_NAME: "Hol"})
    assert state_of(hass, "select.hol_display") == "fan_speed"

    await call(hass, "select.select_option", "select.hol_display", option="co2")
    assert device.buttons == [93]
    assert state_of(hass, "select.hol_display") == "co2"

    # Changed on the device itself.
    device.state[90] = 10
    await setup.wait(60)
    assert state_of(hass, "select.hol_display") == "time"


async def test_display_of_local_device_through_cloud(hass, birou, cloud, setup) -> None:
    """The local API has no display item: it is set with the remote control."""
    await setup.start()
    assert state_of(hass, "select.birou_display") == "unknown"

    await call(hass, "select.select_option", "select.birou_display", option="humidity")
    assert cloud.buttons == [(BIROU_ID, 95)]
    assert birou.commands == []
    assert state_of(hass, "select.birou_display") == "humidity"

    await setup.wait(10)
    assert state_of(hass, "sensor.birou_connection") == "local"
    assert state_of(hass, "select.birou_display") == "humidity"


async def test_display_of_local_device_over_bluetooth(hass, mic, cloud, ble, setup) -> None:
    """Bluetooth tells the display item of a device that is polled locally."""
    device = ble[MIC_BLE] = FakeBle(cloud_state(MIC_CLOUD, display=5))
    await setup.start()
    assert state_of(hass, "sensor.dormitor_mic_connection") == "local"
    assert state_of(hass, "select.dormitor_mic_display") == "humidity"

    await call(hass, "select.select_option", "select.dormitor_mic_display", option="time")
    assert device.buttons == [100]
    assert cloud.buttons == []
    assert state_of(hass, "select.dormitor_mic_display") == "time"

    await setup.wait(10)
    assert state_of(hass, "select.dormitor_mic_display") == "time"


async def test_display_reported_by_cloud(hass, cloud, socket, setup) -> None:
    """The cloud tells the display item, unless its state ends before it."""
    cloud.add(MIC_ID, "Dormitor mic", cloud_state(MIC_CLOUD, display=3))
    await setup.start()
    assert state_of(hass, "select.dormitor_mic_display") == "co2"

    socket.push(MIC_ID, cloud_state(MIC_CLOUD, display=9))
    await setup.settle()
    assert state_of(hass, "select.dormitor_mic_display") == "date"

    # The last item is kept.
    socket.push(MIC_ID, MIC_CLOUD)
    await setup.settle()
    assert state_of(hass, "select.dormitor_mic_display") == "date"


async def test_poll_does_not_undo_command_under_way(hass, birou, ble, setup, freezer) -> None:
    """A poll during a slow command does not show the state from before it."""
    device = ble[BIROU_BLE] = FakeBle(BIROU_CLOUD)
    await setup.start()
    await call(hass, "select.select_option", "select.birou_display", option="t_in")
    assert state_of(hass, "select.birou_display") == "t_in"

    async def run() -> None:
        # Not until everything is done: the command is not, by design.
        for _ in range(20):
            await asyncio.sleep(0)

    device.hold = asyncio.Event()
    command = asyncio.create_task(
        call(hass, "select.select_option", "select.birou_display", option="fan_speed")
    )
    try:
        await run()
        assert state_of(hass, "select.birou_display") == "fan_speed"

        # The local poll is due; Bluetooth last told the item from before.
        polls = birou.polls
        freezer.tick(timedelta(seconds=10))
        async_fire_time_changed(hass)
        await run()
        assert state_of(hass, "select.birou_display") == "fan_speed"
    finally:
        device.hold.set()
        await command

    await setup.settle()
    assert device.buttons == [91, 90]
    assert state_of(hass, "select.birou_display") == "fan_speed"
    # Polled once the command is done.
    assert birou.polls > polls
