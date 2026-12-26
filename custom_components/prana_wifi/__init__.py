"""The prana_wifi integration."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any

from aiohttp import ClientSession

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_ADDRESS,
    CONF_NAME,
    CONF_PASSWORD,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import PranaDevice, PranaWifiAuthError, PranaWifiClient, PranaWifiConnectionError
from .ble import PranaBluetooth
from .const import (
    CONF_CONNECTION,
    CONF_DEVICES,
    CONF_HOSTS,
    CONNECTION_AUTO,
    CONNECTION_CLOUD,
)
from .coordinator import PranaCoordinator
from .discovery import PranaDiscovery
from .push import PranaCloudPush
from .state import PranaState

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.SENSOR,
    Platform.NUMBER,
    Platform.CLIMATE,
    Platform.SWITCH,
    Platform.SELECT,
]

# How long the setup waits for the devices to be found on the local network.
# Devices that were reached there before get more time, to not start them
# with the older state of the cloud.
DISCOVERY_TIMEOUT = 3
KNOWN_DISCOVERY_TIMEOUT = 10

# Device fields kept in the config entry, to set up without the cloud.
STORED_FIELDS = (
    "device_id",
    "name",
    "prana_name",
    "device_type",
    "mac",
    "fw_version",
    "auto_plus",
    "inside_t_2",
    "local",
    "max_speed",
    "neo",
)


@dataclass
class PranaWifiData:
    """Runtime data for prana_wifi integration."""

    coordinators: dict[str, PranaCoordinator]


type PranaWifiConfigEntry = ConfigEntry[PranaWifiData]


async def _async_identify(
    client: PranaWifiClient, device: PranaDevice, stored: dict[str, Any] | None
) -> PranaState | None:
    """Complete a device of the cloud and return its cloud state, if any."""
    state = None
    try:
        state = await client.identify(device)
    except (PranaWifiAuthError, PranaWifiConnectionError) as err:
        _LOGGER.debug("%s: no details from the cloud: %s", device.name, err)
    if stored:
        device.mac = device.mac or stored.get("mac")
        device.fw_version = device.fw_version or stored.get("fw_version")
        device.auto_plus = stored.get("auto_plus", True)
        device.inside_t_2 = stored.get("inside_t_2", False)
        device.local = stored.get("local", False)
        device.max_speed = stored.get("max_speed")
        device.neo = stored.get("neo")
    return state


async def async_setup_entry(hass: HomeAssistant, entry: PranaWifiConfigEntry) -> bool:
    """Set up prana_wifi from a config entry: an account, or a Bluetooth device."""
    session = async_get_clientsession(hass)
    store_devices: Callable[[], None] | None = None
    if CONF_ADDRESS in entry.data:
        coordinators = _bluetooth_device(hass, entry, session)
    else:
        coordinators, store_devices = await _async_account_devices(hass, entry, session)

    # A device that is unreachable now does not hold back the others.
    await asyncio.gather(
        *(coordinator.async_refresh() for coordinator in coordinators.values())
    )
    if store_devices is not None:
        store_devices()

    entry.runtime_data = PranaWifiData(coordinators=coordinators)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    options = dict(entry.options)

    async def options_updated(hass: HomeAssistant, entry: PranaWifiConfigEntry) -> None:
        """Reload the entry to apply new options."""
        # The entry is updated to store the devices as well.
        if entry.options != options:
            await hass.config_entries.async_reload(entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(options_updated))

    return True


def _bluetooth_device(
    hass: HomeAssistant, entry: PranaWifiConfigEntry, session: ClientSession
) -> dict[str, PranaCoordinator]:
    """Set up a device that is reached over Bluetooth only."""
    address: str = entry.data[CONF_ADDRESS]
    device = PranaDevice(
        device_id=address.replace(":", "").lower(),
        name=entry.data[CONF_NAME],
        prana_name=entry.data[CONF_NAME],
        device_type="",
        address=address,
    )
    coordinator = PranaCoordinator(
        hass,
        entry,
        session,
        device,
        bluetooth=PranaBluetooth(hass, session, address, device.name),
    )
    return {device.device_id: coordinator}


async def _async_account_devices(
    hass: HomeAssistant, entry: PranaWifiConfigEntry, session: ClientSession
) -> tuple[dict[str, PranaCoordinator], Callable[[], None]]:
    """Set up the devices of a Prana account.

    Returns their coordinators, and what stores the devices in the config entry.
    """
    client = PranaWifiClient(
        session,
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
    )
    stored: list[dict[str, Any]] = entry.data.get(CONF_DEVICES, [])
    cloud_states: list[PranaState | None]

    try:
        await client.authenticate()
        devices = await client.get_devices()
    except PranaWifiAuthError as err:
        raise ConfigEntryAuthFailed("Invalid authentication") from err
    except PranaWifiConnectionError as err:
        if not stored:
            raise ConfigEntryNotReady("Unable to connect to API") from err
        _LOGGER.warning("Prana cloud unreachable, using the last known devices: %s", err)
        devices = [PranaDevice(**device) for device in stored]
        cloud_states = [None] * len(devices)
    else:
        known = {device["device_id"]: device for device in stored}
        cloud_states = await asyncio.gather(
            *(
                _async_identify(client, device, known.get(device.device_id))
                for device in devices
            )
        )

    connection = entry.options.get(CONF_CONNECTION, CONNECTION_AUTO)
    discovery: PranaDiscovery | None = None
    # Addresses set in the options win over discovery.
    hosts: dict[str, str] = {}
    if connection == CONNECTION_AUTO:
        hosts = entry.options.get(CONF_HOSTS, {})
        discovery = PranaDiscovery(hass)
        await discovery.async_start()
        entry.async_on_unload(discovery.async_stop)
        awaited = [
            device for device in devices if device.mac and device.device_id not in hosts
        ]
        await discovery.async_wait({device.mac for device in awaited}, DISCOVERY_TIMEOUT)
        await discovery.async_wait(
            {device.mac for device in awaited if device.local},
            KNOWN_DISCOVERY_TIMEOUT - DISCOVERY_TIMEOUT,
        )

    @callback
    def store_devices() -> None:
        """Keep the devices in the config entry, with what they told locally."""
        found = [
            {field: getattr(device, field) for field in STORED_FIELDS}
            for device in devices
        ]
        if found != entry.data.get(CONF_DEVICES):
            hass.config_entries.async_update_entry(
                entry, data={**entry.data, CONF_DEVICES: found}
            )

    push = PranaCloudPush(hass, session, client)
    coordinators: dict[str, PranaCoordinator] = {}
    for device, cloud_state in zip(devices, cloud_states):
        host = hosts.get(device.device_id)
        if discovery is not None and not host:
            host = discovery.host(device.mac)
        address = device.bluetooth_address
        coordinator = PranaCoordinator(
            hass,
            entry,
            session,
            device,
            client=client,
            push=push,
            bluetooth=(
                PranaBluetooth(hass, session, address, device.name)
                if address and connection != CONNECTION_CLOUD
                else None
            ),
            host=host,
            cloud_state=cloud_state,
            store_devices=store_devices,
        )
        if discovery is not None and device.mac and device.device_id not in hosts:
            entry.async_on_unload(
                discovery.async_listen(device.mac, coordinator.async_set_host)
            )
        coordinators[device.device_id] = coordinator
    return coordinators, store_devices


async def async_unload_entry(hass: HomeAssistant, entry: PranaWifiConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
