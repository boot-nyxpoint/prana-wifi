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
from .state import PranaState, PranaStateError, parse_cloud_state

_LOGGER = logging.getLogger(__name__)

HEARTBEAT = 30
RECONNECT_MIN = 10
RECONNECT_MAX = 600


def _describe(err: Exception) -> str:
    """Describe a failed connection without its address, which holds the token."""
    if isinstance(err, ClientResponseError):
        return f"{type(err).__name__}: HTTP {err.status} {err.message}"
    return repr(err)


class PranaCloudPush:
    """Subscribe to the cloud state of devices.

    The connection is open only while at least one device is subscribed.
    """

    def __init__(
        self, hass: HomeAssistant, session: ClientSession, client: PranaWifiClient
    ) -> None:
        """Initialize the push client."""
        self._hass = hass
        self._session = session
        self._client = client
        # device id -> (subscription id, callback)
        self._subscriptions: dict[str, tuple[int, Callable[[PranaState], None]]] = {}
        self._device_ids: dict[int, str] = {}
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
        if device_id in self._subscriptions:
            return
        self._last_id += 1
        self._subscriptions[device_id] = (self._last_id, update)
        self._device_ids[self._last_id] = device_id
        if self._ws is not None:
            self._send(self._ws, self._command(device_id, self._last_id))
        elif self._task is None:
            self._task = self._hass.async_create_background_task(
                self._run(), "prana_wifi cloud push"
            )

    @callback
    def unsubscribe(self, device_id: str) -> None:
        """Stop the updates of a device."""
        subscription = self._subscriptions.pop(device_id, None)
        if subscription is None:
            return
        del self._device_ids[subscription[0]]
        if not self._subscriptions:
            self.async_stop()
        elif self._ws is not None:
            self._send(
                self._ws,
                {**self._command(device_id, subscription[0]), "unsubscribe": True},
            )

    @callback
    def async_stop(self) -> None:
        """Close the connection."""
        if self._task is not None:
            self._task.cancel()
            self._task = None
        self._ws = None

    def _command(self, device_id: str, subscription_id: int) -> dict[str, Any]:
        return {
            "entityType": "DEVICE",
            "entityId": device_id,
            "scope": "CLIENT_SCOPE",
            "keys": "state",
            "cmdId": subscription_id,
        }

    def _send(self, ws: ClientWebSocketResponse, *commands: dict[str, Any]) -> None:
        async def send() -> None:
            try:
                await ws.send_json({"attrSubCmds": commands})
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
                            {
                                "attrSubCmds": [
                                    self._command(device_id, subscription[0])
                                    for device_id, subscription in self._subscriptions.items()
                                ]
                            }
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
        subscription = self._subscriptions.get(
            self._device_ids.get(message.get("subscriptionId"), "")
        )
        values = (message.get("data") or {}).get("state")
        if subscription is None or not values:
            return
        try:
            # Values are [timestamp, value] pairs.
            state = replace(
                parse_cloud_state(values[-1][1]), reported=values[-1][0] / 1000
            )
        except (IndexError, TypeError, PranaStateError) as err:
            _LOGGER.debug("Ignoring cloud push update: %r", err)
            return
        subscription[1](state)
