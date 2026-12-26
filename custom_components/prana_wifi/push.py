"""State updates pushed by the Prana cloud over its telemetry WebSocket."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import replace
import logging
from typing import Any

from aiohttp import (
    ClientError,
    ClientResponseError,
    ClientSession,
    ClientWebSocketResponse,
    WSMsgType,
)

from homeassistant.core import HomeAssistant, callback

from .api import PranaWifiAuthError, PranaWifiClient, PranaWifiConnectionError
from .const import API_WS_URL
from .state import (
    TELEMETRY,
    PranaState,
    PranaStateError,
    Telemetry,
    parse_cloud_state,
    parse_telemetry,
)

_LOGGER = logging.getLogger(__name__)

HEARTBEAT = 30
RECONNECT_MIN = 10
RECONNECT_MAX = 600

# What is subscribed to of a device: its state, which it sends now and then,
# and the readings of its sensors, which it sends every minute.
STATE = "state"
READINGS = "readings"

type Subscription = tuple[str, str]


def _describe(err: Exception) -> str:
    """Describe a failed connection without its address, which holds the token."""
    if isinstance(err, ClientResponseError):
        return f"{type(err).__name__}: HTTP {err.status} {err.message}"
    return repr(err)


def _command(subscription: Subscription, subscription_id: int) -> tuple[str, dict[str, Any]]:
    """Return the list a subscription command goes in, and the command."""
    device_id, kind = subscription
    command = {"entityType": "DEVICE", "entityId": device_id, "cmdId": subscription_id}
    if kind == STATE:
        return "attrSubCmds", command | {"scope": "CLIENT_SCOPE", "keys": STATE}
    return "tsSubCmds", command | {
        "scope": "LATEST_TELEMETRY",
        "keys": ",".join(TELEMETRY),
    }


def _payload(commands: list[tuple[str, dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    payload: dict[str, list[dict[str, Any]]] = {}
    for group, command in commands:
        payload.setdefault(group, []).append(command)
    return payload


class PranaCloudPush:
    """Subscribe to what the cloud receives from devices.

    The connection is open only while there is at least one subscription.
    """

    def __init__(
        self, hass: HomeAssistant, session: ClientSession, client: PranaWifiClient
    ) -> None:
        """Initialize the push client."""
        self._hass = hass
        self._session = session
        self._client = client
        # subscription -> (subscription id, callback)
        self._subscriptions: dict[Subscription, tuple[int, Callable[[Any], None]]] = {}
        self._subscribed: dict[int, Subscription] = {}
        self._last_id = 0
        self._ws: ClientWebSocketResponse | None = None
        self._task: asyncio.Task[None] | None = None

    @property
    def connected(self) -> bool:
        """Return whether the cloud is delivering updates."""
        return self._ws is not None

    @callback
    def subscribe(self, device_id: str, update: Callable[[PranaState], None]) -> None:
        """Call `update` with every state the cloud receives from a device."""
        self._subscribe((device_id, STATE), update)

    @callback
    def subscribe_readings(
        self, device_id: str, update: Callable[[Telemetry], None]
    ) -> None:
        """Call `update` with the sensor readings the cloud receives from a device."""
        self._subscribe((device_id, READINGS), update)

    @callback
    def unsubscribe(self, device_id: str) -> None:
        """Stop the state updates of a device."""
        self._unsubscribe((device_id, STATE))

    @callback
    def unsubscribe_readings(self, device_id: str) -> None:
        """Stop the sensor readings of a device."""
        self._unsubscribe((device_id, READINGS))

    @callback
    def async_stop(self) -> None:
        """Close the connection."""
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._ws = None

    def _subscribe(self, subscription: Subscription, update: Callable[[Any], None]) -> None:
        if subscription in self._subscriptions:
            return
        self._last_id += 1
        self._subscriptions[subscription] = (self._last_id, update)
        self._subscribed[self._last_id] = subscription
        if self._ws is not None:
            self._send(self._ws, _command(subscription, self._last_id))
        elif self._task is None:
            self._task = self._hass.async_create_background_task(
                self._run(), "prana_wifi cloud push"
            )

    def _unsubscribe(self, subscription: Subscription) -> None:
        subscribed = self._subscriptions.pop(subscription, None)
        if subscribed is None:
            return
        del self._subscribed[subscribed[0]]
        if not self._subscriptions:
            self.async_stop()
        elif self._ws is not None:
            group, command = _command(subscription, subscribed[0])
            self._send(self._ws, (group, command | {"unsubscribe": True}))

    def _send(self, ws: ClientWebSocketResponse, *commands: tuple[str, dict[str, Any]]) -> None:
        async def send() -> None:
            try:
                await ws.send_json(_payload(list(commands)))
            except (ClientError, ConnectionError) as err:
                # The reader notices the broken connection and reconnects.
                _LOGGER.debug("Cloud push command failed: %r", err)

        self._hass.async_create_background_task(send(), "prana_wifi cloud push command")

    async def _run(self) -> None:
        """Keep the connection open, reconnecting with a growing delay."""
        delay = RECONNECT_MIN
        fresh_token = False
        while True:
            try:
                token = await self._client.get_token(fresh_token)
                async with self._session.ws_connect(
                    API_WS_URL, params={"token": token}, heartbeat=HEARTBEAT
                ) as ws:
                    self._ws = ws
                    try:
                        await ws.send_json(
                            _payload(
                                [
                                    _command(subscription, subscribed[0])
                                    for subscription, subscribed in self._subscriptions.items()
                                ]
                            )
                        )
                        delay = RECONNECT_MIN
                        async for message in ws:
                            if message.type is WSMsgType.TEXT:
                                self._handle(message.json())
                    finally:
                        if self._ws is ws:
                            self._ws = None
                _LOGGER.debug("Cloud push connection closed")
            except (
                ClientError,
                ConnectionError,
                TimeoutError,
                ValueError,
                PranaWifiAuthError,
                PranaWifiConnectionError,
            ) as err:
                _LOGGER.debug("Cloud push connection failed: %s", _describe(err))
            # The server closes the connection when the token expires.
            fresh_token = True
            await asyncio.sleep(delay)
            delay = min(delay * 2, RECONNECT_MAX)

    def _handle(self, message: Any) -> None:
        """Pass a subscription update on to the subscriber of the device."""
        if not isinstance(message, dict):
            return
        subscription = self._subscribed.get(message.get("subscriptionId"))
        data = message.get("data")
        if subscription is None or not isinstance(data, dict):
            return
        update = self._subscriptions[subscription][1]
        if subscription[1] == READINGS:
            if readings := parse_telemetry(data):
                update(readings)
            return
        values = data.get(STATE)
        if not values:
            return
        try:
            # Values are [timestamp, value] pairs.
            state = replace(
                parse_cloud_state(values[-1][1]), reported=values[-1][0] / 1000
            )
        except (IndexError, TypeError, PranaStateError) as err:
            _LOGGER.debug("Ignoring cloud push update: %r", err)
            return
        update(state)
