"""Find Prana devices on the local network (mDNS)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging

from zeroconf import IPVersion, ServiceStateChange, Zeroconf
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo

from homeassistant.components import zeroconf
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback

_LOGGER = logging.getLogger(__name__)

# Devices announce themselves as "<MAC>._prana._tcp.local.". The announced port
# is not the one of the HTTP API, which listens on port 80.
SERVICE_TYPE = "_prana._tcp.local."
RESOLVE_TIMEOUT_MS = 3000
# Pauses before each attempt to resolve the address of an announced device.
RESOLVE_DELAYS = (0, 1, 3, 10, 60, 300)


class PranaDiscovery:
    """Track the address of every Prana device announced on the network."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the discovery."""
        self._hass = hass
        self._hosts: dict[str, str] = {}
        self._listeners: dict[str, Callable[[str], None]] = {}
        self._changed = asyncio.Event()
        self._browser: AsyncServiceBrowser | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    async def async_start(self) -> None:
        """Start browsing."""
        self._browser = AsyncServiceBrowser(
            await zeroconf.async_get_instance(self._hass),
            SERVICE_TYPE,
            handlers=[self._service_changed],
        )

    async def async_stop(self) -> None:
        """Stop browsing."""
        if self._browser is not None:
            await self._browser.async_cancel()
            self._browser = None
        for task in self._tasks:
            task.cancel()

    def host(self, mac: str | None) -> str | None:
        """Return the address of a device, None if it was not found yet."""
        return self._hosts.get(mac) if mac else None

    @callback
    def async_listen(self, mac: str, update: Callable[[str], None]) -> CALLBACK_TYPE:
        """Call `update` with every new address of a device."""
        self._listeners[mac] = update

        @callback
        def remove() -> None:
            self._listeners.pop(mac, None)

        return remove

    async def async_wait(self, macs: set[str], timeout: float) -> None:
        """Wait until the given devices are found, at most `timeout` seconds."""
        try:
            async with asyncio.timeout(timeout):
                while not macs <= self._hosts.keys():
                    self._changed.clear()
                    await self._changed.wait()
        except TimeoutError:
            _LOGGER.debug("Not found on the network: %s", macs - self._hosts.keys())

    def _service_changed(
        self,
        zeroconf: Zeroconf,
        service_type: str,
        name: str,
        state_change: ServiceStateChange,
    ) -> None:
        # A removed device keeps its address: polling notices when it is gone.
        if state_change is not ServiceStateChange.Removed:
            task = self._hass.async_create_background_task(
                self._async_resolve(zeroconf, name), f"prana_wifi resolve {name}"
            )
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _async_resolve(self, zeroconf: Zeroconf, name: str) -> None:
        info = AsyncServiceInfo(SERVICE_TYPE, name)
        for delay in RESOLVE_DELAYS:
            await asyncio.sleep(delay)
            if (
                info.load_from_cache(zeroconf)
                or await info.async_request(zeroconf, RESOLVE_TIMEOUT_MS)
            ) and (addresses := info.ip_addresses_by_version(IPVersion.V4Only)):
                break
        else:
            _LOGGER.debug("No address for %s", name)
            return
        mac = name.partition(".")[0].upper()
        # A device is on a local network, whatever an announcement says.
        local = [
            address
            for address in addresses
            if address.is_private
            and not (address.is_loopback or address.is_unspecified)
        ]
        if not local:
            _LOGGER.debug("Ignoring %s: %s is not a local address", name, addresses[0])
            return
        host = str(local[0])
        if self._hosts.get(mac) == host:
            return
        _LOGGER.debug("Found %s at %s", mac, host)
        self._hosts[mac] = host
        self._changed.set()
        if (update := self._listeners.get(mac)) is not None:
            update(host)
