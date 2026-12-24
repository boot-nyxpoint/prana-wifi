"""The prana_wifi integration."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import PranaDevice, PranaWifiAuthError, PranaWifiClient, PranaWifiConnectionError
from .const import CONF_DEVICES, CONF_HOSTS
from .coordinator import PranaCoordinator
from .discovery import PranaDiscovery
from .push import PranaCloudPush
from .state import PranaState

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.SENSOR, Platform.NUMBER, Platform.CLIMATE, Platform.SWITCH]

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
)


@dataclass
class PranaWifiData:
    """Runtime data for prana_wifi integration."""

    client: PranaWifiClient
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
    return state


async def async_setup_entry(hass: HomeAssistant, entry: PranaWifiConfigEntry) -> bool:
    """Set up prana_wifi from a config entry."""
    session = async_get_clientsession(hass)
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

    discovery = PranaDiscovery(hass)
    await discovery.async_start()
    entry.async_on_unload(discovery.async_stop)

    # Addresses set in the options win over discovery.
    hosts: dict[str, str] = entry.options.get(CONF_HOSTS, {})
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
        coordinator = PranaCoordinator(
            hass,
            entry,
            session,
            client,
            push,
            device,
            host or discovery.host(device.mac),
            cloud_state,
            store_devices,
        )
        if not host and device.mac:
            entry.async_on_unload(
                discovery.async_listen(device.mac, coordinator.async_set_host)
            )
        coordinators[device.device_id] = coordinator

    # A device that is unreachable now does not hold back the others.
    await asyncio.gather(
        *(coordinator.async_refresh() for coordinator in coordinators.values())
    )

    store_devices()

    entry.runtime_data = PranaWifiData(client=client, coordinators=coordinators)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    options = dict(entry.options)

    async def options_updated(hass: HomeAssistant, entry: PranaWifiConfigEntry) -> None:
        """Reload the entry to apply new options."""
        # The entry is updated to store the devices as well.
        if entry.options != options:
            await hass.config_entries.async_reload(entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(options_updated))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: PranaWifiConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
