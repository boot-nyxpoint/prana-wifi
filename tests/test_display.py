"""Tests for the display select support."""
from unittest.mock import AsyncMock

from custom_components.prana_wifi.api import PranaWifiClient
from custom_components.prana_wifi.const import DISPLAY_MODES, STATE_DISPLAY_OFFSET


def _client() -> PranaWifiClient:
    return PranaWifiClient(None, "user", "pass")


def test_parse_display_from_state():
    """The display byte maps to the option key."""
    client = _client()
    for option, (_, value) in DISPLAY_MODES.items():
        state = bytearray(STATE_DISPLAY_OFFSET + 10)
        state[STATE_DISPLAY_OFFSET] = value
        assert client._parse_state_display(bytes(state)) == option


def test_parse_display_short_or_unknown_state():
    """A short state or an unknown value gives None."""
    client = _client()
    assert client._parse_state_display(bytes(STATE_DISPLAY_OFFSET)) is None
    state = bytearray(STATE_DISPLAY_OFFSET + 1)
    state[STATE_DISPLAY_OFFSET] = 8
    assert client._parse_state_display(bytes(state)) is None


async def test_set_display_sends_button():
    """set_display sends the direct display button."""
    client = _client()
    client.button_clicked = AsyncMock()
    await client.set_display("device", "co2")
    client.button_clicked.assert_awaited_once_with("device", 93)
    client.button_clicked.reset_mock()
    await client.set_display("device", "time")
    client.button_clicked.assert_awaited_once_with("device", 100)


async def test_display_select_entity(hass):
    """The select entity is created, shows the state and sends commands."""
    from unittest.mock import patch

    from pytest_homeassistant_custom_component.common import MockConfigEntry

    from custom_components.prana_wifi.api import PranaDevice
    from custom_components.prana_wifi.const import DOMAIN

    state = bytearray(STATE_DISPLAY_OFFSET + 10)
    state[3] = 1
    state[STATE_DISPLAY_OFFSET] = 3
    client = _client()
    client.authenticate = AsyncMock(return_value=True)
    client.get_devices = AsyncMock(return_value=[
        PranaDevice("dev1", "Prana", "prana", "150", {})
    ])
    client.get_raw_state = AsyncMock(return_value={
        "state": {"value": state.hex(), "last_updated": 0}
    })
    client.button_clicked = AsyncMock()

    entry = MockConfigEntry(domain=DOMAIN, data={"username": "u", "password": "p"})
    entry.add_to_hass(hass)
    with patch("custom_components.prana_wifi.PranaWifiClient", return_value=client):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    entity_id = "select.prana_display"
    assert hass.states.get(entity_id).state == "co2"
    assert hass.states.get(entity_id).attributes["options"] == list(DISPLAY_MODES)

    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": entity_id, "option": "time"}, blocking=True,
    )
    client.button_clicked.assert_awaited_with("dev1", 100)
    assert hass.states.get(entity_id).state == "time"
