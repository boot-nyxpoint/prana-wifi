"""Bluetooth connection to a Prana device.

The state of a device is read from one characteristic of its Bluetooth
service, and the buttons of its remote control are pressed by writing to
another. The device is reached through a Bluetooth adapter of Home Assistant,
or through a Shelly device that can connect to Bluetooth devices (firmware
2.3.0 and newer).

A device accepts one Bluetooth connection at a time and does not advertise
meanwhile, so a connection is only kept for a few seconds.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from datetime import datetime
import logging
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout, DigestAuthMiddleware
from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import CALLBACK_TYPE, HomeAssistant
from homeassistant.helpers.event import async_call_later

from .state import PranaState, PranaStateError, parse_state_block

_LOGGER = logging.getLogger(__name__)

COMMAND_UUID = "0000cccc-0000-1000-8000-00805f9b34fb"
STATE_UUID = "0000ccce-0000-1000-8000-00805f9b34fb"
# The same service and characteristics, as the Shelly API names them.
SHELLY_SERVICE = "baba"
SHELLY_COMMAND = "cccc"
SHELLY_STATE = "ccce"

PRESS_BUTTON = b"\xbe\xef\x04"
REQUEST_STATE = bytes.fromhex("beef0501000000005a")
# A notified state has a header before the state block.
NOTIFIED_HEADER = 9
NOTIFIED_LENGTH = NOTIFIED_HEADER + 70
NOTIFY_TIMEOUT = 5

# Seconds a connection is kept after it was used.
LINGER = 5
RPC_TIMEOUT = ClientTimeout(total=8)
# A Shelly device waits a minute for a device to advertise; that is too long.
CONNECT_TIMEOUT = ClientTimeout(total=12)
# Seconds for which it is remembered whether a Shelly device can connect.
GATEWAY_CHECK_INTERVAL = 3600
# Shelly devices tried, the ones with the best signal first.
MAX_GATEWAYS = 2


class PranaBleError(Exception):
    """The device did not answer over Bluetooth."""


class PranaBleUnreachable(PranaBleError):
    """No connection to the device could be made."""


class PranaHaBle:
    """A device reached through a Bluetooth adapter of Home Assistant."""

    def __init__(self, hass: HomeAssistant, address: str, name: str) -> None:
        """Initialize the connection, without connecting."""
        self._hass = hass
        self._address = address
        self._name = name
        self._client: BleakClientWithServiceCache | None = None
        self._lock = asyncio.Lock()
        self._cancel_disconnect: CALLBACK_TYPE | None = None

    @property
    def reachable(self) -> bool:
        """Return whether an adapter that can connect hears the device."""
        return (
            bluetooth.async_ble_device_from_address(
                self._hass, self._address, connectable=True
            )
            is not None
        )

    async def read_state(self) -> bytes:
        """Read the state block."""
        return await self._run(self._read_state)

    async def write(self, data: bytes) -> None:
        """Write a command."""
        await self._run(
            lambda client: client.write_gatt_char(COMMAND_UUID, data, response=True)
        )

    async def async_close(self) -> None:
        """Disconnect."""
        async with self._lock:
            await self._disconnect()

    async def _run(
        self, operation: Callable[[BleakClientWithServiceCache], Awaitable[Any]]
    ) -> Any:
        async with self._lock:
            if self._cancel_disconnect is not None:
                self._cancel_disconnect()
                self._cancel_disconnect = None
            client = await self._connect()
            try:
                result = await operation(client)
            except (BleakError, TimeoutError) as err:
                await self._disconnect()
                raise PranaBleError(f"Bluetooth: {err!r}") from err
            self._cancel_disconnect = async_call_later(
                self._hass, LINGER, self._linger_expired
            )
            return result

    async def _connect(self) -> BleakClientWithServiceCache:
        if self._client is not None and self._client.is_connected:
            return self._client
        device = bluetooth.async_ble_device_from_address(
            self._hass, self._address, connectable=True
        )
        if device is None:
            raise PranaBleUnreachable("Bluetooth: the device is not in range")
        try:
            self._client = await establish_connection(
                BleakClientWithServiceCache, device, self._name
            )
        except (BleakError, TimeoutError) as err:
            raise PranaBleUnreachable(f"Bluetooth: {err!r}") from err
        return self._client

    async def _disconnect(self) -> None:
        if self._cancel_disconnect is not None:
            self._cancel_disconnect()
            self._cancel_disconnect = None
        client, self._client = self._client, None
        if client is not None:
            with suppress(BleakError, TimeoutError):
                await client.disconnect()

    def _linger_expired(self, now: datetime) -> None:
        self._cancel_disconnect = None
        self._hass.async_create_background_task(
            self.async_close(), f"prana_wifi disconnect {self._name}"
        )

    async def _read_state(self, client: BleakClientWithServiceCache) -> bytes:
        if client.services.get_characteristic(STATE_UUID) is not None:
            return bytes(await client.read_gatt_char(STATE_UUID))
        # Older devices only notify their state, when asked for it.
        received = bytearray()
        complete = asyncio.Event()

        def notified(_: Any, data: bytearray) -> None:
            received.extend(data)
            if len(received) >= NOTIFIED_LENGTH:
                complete.set()

        await client.start_notify(COMMAND_UUID, notified)
        try:
            await client.write_gatt_char(COMMAND_UUID, REQUEST_STATE, response=True)
            async with asyncio.timeout(NOTIFY_TIMEOUT):
                await complete.wait()
        finally:
            await client.stop_notify(COMMAND_UUID)
        return bytes(received[NOTIFIED_HEADER:])


# The user of a Shelly device that has a password.
SHELLY_USERNAME = "admin"
# Where it is kept, for every device, which Shelly devices can connect.
GATEWAY_CHECKS = "prana_wifi_gateway_checks"


class PranaShellyBle:
    """A device reached through a Shelly device, over its local API."""

    def __init__(self, session: ClientSession, host: str, address: str) -> None:
        """Initialize the connection, without connecting."""
        self.host = host
        self._session = session
        self._address = address.lower()
        self._password: str | None = None
        self._auth: tuple[DigestAuthMiddleware, ...] = ()

    def set_password(self, password: str | None) -> None:
        """Use the password of the Shelly device, if it has one."""
        if password != self._password:
            self._password = password
            self._auth = (
                (DigestAuthMiddleware(SHELLY_USERNAME, password),) if password else ()
            )

    async def can_connect(self) -> bool:
        """Return whether the Shelly device can connect to Bluetooth devices."""
        try:
            await self._rpc("BLE.Client.ListConnections", RPC_TIMEOUT)
        except PranaBleError:
            return False
        return True

    async def read_state(self) -> bytes:
        """Read the state block."""
        await self._connect()
        result = await self._rpc(
            "BLE.Client.Read",
            RPC_TIMEOUT,
            addr=self._address,
            svc=SHELLY_SERVICE,
            chr=SHELLY_STATE,
        )
        try:
            return bytes.fromhex(result["data"])
        except (KeyError, TypeError, ValueError) as err:
            raise PranaBleError(f"Unexpected answer of {self.host}: {result!r}") from err

    async def write(self, data: bytes) -> None:
        """Write a command."""
        await self._connect()
        await self._rpc(
            "BLE.Client.Write",
            RPC_TIMEOUT,
            addr=self._address,
            svc=SHELLY_SERVICE,
            chr=SHELLY_COMMAND,
            data=data.hex(),
        )

    async def _connect(self) -> None:
        """Connect, or keep the connection that is there for some more seconds."""
        try:
            await self._rpc(
                "BLE.Client.Connect",
                CONNECT_TIMEOUT,
                addr=self._address,
                idle_timeout_ms=LINGER * 1000,
            )
        except PranaBleError as err:
            # The Shelly device goes on trying; make it let go of the device.
            with suppress(PranaBleError):
                await self._rpc("BLE.Client.Disconnect", RPC_TIMEOUT, addr=self._address)
            raise PranaBleUnreachable(str(err)) from err

    async def _rpc(self, method: str, timeout: ClientTimeout, **params: Any) -> Any:
        try:
            async with self._session.post(
                f"http://{self.host}/rpc",
                json={"id": 1, "method": method, "params": params},
                timeout=timeout,
                middlewares=self._auth,
            ) as response:
                reply = await response.json(content_type=None)
        except (ClientError, TimeoutError, ValueError) as err:
            raise PranaBleError(f"{method} on {self.host}: {err!r}") from err
        if not isinstance(reply, dict) or "error" in reply or "result" not in reply:
            raise PranaBleError(f"{method} on {self.host}: {reply!r}")
        return reply["result"]


class PranaBluetooth:
    """Reads the state and presses the buttons of a device over Bluetooth."""

    fresh = True

    def __init__(
        self, hass: HomeAssistant, session: ClientSession, address: str, name: str
    ) -> None:
        """Initialize, without connecting."""
        self._hass = hass
        self._session = session
        self._address = address.upper()
        self._adapter = PranaHaBle(hass, self._address, name)
        self._gateways: dict[str, PranaShellyBle] = {}
        # host -> (can connect to Bluetooth devices, when that was checked).
        # Shared: a device that is only heard must not have it asked again.
        self._checked: dict[str, tuple[bool, float]] = hass.data.setdefault(
            GATEWAY_CHECKS, {}
        )

    async def get_state(self) -> PranaState:
        """Read the state of the device."""
        try:
            return parse_state_block(await self._through(lambda link: link.read_state()))
        except PranaStateError as err:
            raise PranaBleError(str(err)) from err

    async def press(self, button: int) -> None:
        """Press a button of the remote control."""
        await self._through(lambda link: link.write(PRESS_BUTTON + bytes([button])))

    async def async_close(self) -> None:
        """Disconnect."""
        await self._adapter.async_close()

    async def can_reach(self) -> bool:
        """Return whether there is something to connect to the device with."""
        return bool(await self._links())

    async def _through(
        self, operation: Callable[[PranaHaBle | PranaShellyBle], Awaitable[Any]]
    ) -> Any:
        """Do something over the first connection that can be made."""
        error: PranaBleError = PranaBleUnreachable(
            "No Bluetooth adapter or Shelly device reaches the device"
        )
        for link in await self._links():
            try:
                return await operation(link)
            except PranaBleUnreachable as err:
                # Nothing was sent, so another connection may be tried.
                error = err
        raise error

    async def _links(self) -> list[PranaHaBle | PranaShellyBle]:
        """Return the connections to try: an adapter first, then Shelly devices."""
        links: list[PranaHaBle | PranaShellyBle] = []
        if self._adapter.reachable:
            links.append(self._adapter)
        gateways = 0
        for host, password in self._shelly_hosts():
            if gateways == MAX_GATEWAYS:
                break
            gateway = self._gateways.get(host)
            if gateway is None:
                gateway = self._gateways[host] = PranaShellyBle(
                    self._session, host, self._address
                )
            gateway.set_password(password)
            checked = self._checked.get(host)
            now = self._hass.loop.time()
            if checked is None or now - checked[1] > GATEWAY_CHECK_INTERVAL:
                checked = self._checked[host] = (await gateway.can_connect(), now)
            if checked[0]:
                links.append(gateway)
                gateways += 1
        return links

    def _shelly_hosts(self) -> list[tuple[str, str | None]]:
        """Return the Shelly devices that hear the device, best signal first.

        Each comes with its password, if it has one.
        """
        hosts: list[tuple[str, str | None]] = []
        heard = bluetooth.async_scanner_devices_by_address(
            self._hass, self._address, connectable=False
        )
        for found in sorted(heard, key=lambda found: found.advertisement.rssi, reverse=True):
            scanner = self._hass.config_entries.async_entry_for_domain_unique_id(
                bluetooth.DOMAIN, found.scanner.source
            )
            if scanner is None or scanner.data.get("source_domain") != "shelly":
                continue
            shelly = self._hass.config_entries.async_get_entry(
                scanner.data.get("source_config_entry_id", "")
            )
            if shelly is not None and (host := shelly.data.get(CONF_HOST)):
                hosts.append((host, shelly.data.get(CONF_PASSWORD)))
        return hosts
