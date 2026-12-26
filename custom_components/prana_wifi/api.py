"""API client for Prana WiFi devices."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any
import logging

from aiohttp import ClientError, ClientResponseError, ClientSession, ClientTimeout, ContentTypeError

from .const import API_BASE_URL
from .state import (
    TELEMETRY,
    PranaState,
    PranaStateError,
    Telemetry,
    parse_cloud_state,
    parse_telemetry,
)

API_TIMEOUT = ClientTimeout(total=20)

_LOGGER = logging.getLogger(__name__)

# Attributes of a device that only the cloud has, and that change.
DETAILS = ("wifi_rssi", "filterState")


def _whole(data: dict[str, Any], key: str) -> int | None:
    """Return an attribute that is a whole number, None when there is none."""
    try:
        return int(data[key]["value"])
    except (KeyError, TypeError, ValueError):
        return None


@dataclass
class PranaDevice:
    """Representation of a Prana device."""

    device_id: str
    name: str
    prana_name: str
    device_type: str
    additional_info: dict[str, Any] = field(default_factory=dict)
    # MAC without separators: the mDNS name and local API serial of the device.
    mac: str | None = None
    fw_version: str | None = None
    # What the local API told: it leaves out what a device does not have.
    auto_plus: bool = True
    inside_t_2: bool = False
    # Whether the local API of the device ever answered, and its highest speed.
    local: bool = False
    max_speed: int | None = None
    # Whether it is a Prana Neo; None until the local API told.
    neo: bool | None = None
    # Bluetooth address, for a device that is not in a cloud account.
    address: str | None = None
    # What only the cloud tells: the Wi-Fi signal (dBm), and how contaminated
    # the filter is (percent), which is what the Prana app shows.
    wifi_rssi: int | None = None
    filter_contamination: int | None = None

    @property
    def bluetooth_address(self) -> str | None:
        """Return the Bluetooth address, which is two above the Wi-Fi MAC."""
        if self.address or not self.mac:
            return self.address
        try:
            address = f"{int(self.mac, 16) + 2:012X}"
        except ValueError:
            return None
        return ":".join(address[index : index + 2] for index in range(0, 12, 2))


class PranaWifiAuthError(Exception):
    """Exception for authentication errors."""


class PranaWifiConnectionError(Exception):
    """Exception for connection errors."""


class PranaWifiClient:
    """API client for Prana WiFi devices."""

    def __init__(self, session: ClientSession, username: str, password: str, refresh_token: str = None) -> None:
        """Initialize the API client."""
        self._session = session
        self._username = username
        self._password = password
        self._refresh_token: str | None = refresh_token
        self._token: str | None = None

    async def authenticate(self) -> bool:
        """Authenticate with the API and obtain an access token and a refresh token."""
        url = f"{API_BASE_URL}/auth/login"
        payload = {
            "username": self._username,
            "password": self._password,
        }

        try:
            async with self._session.post(url, json=payload, timeout=API_TIMEOUT) as response:
                if response.status == 401:
                    raise PranaWifiAuthError("Invalid username or password")
                response.raise_for_status()
                data = await response.json()
        except ClientResponseError as err:
            if err.status == 401:
                raise PranaWifiAuthError("Invalid username or password") from err
            raise PranaWifiConnectionError(
                f"Error communicating with API: {err}"
            ) from err
        except (ClientError, TimeoutError) as err:
            raise PranaWifiConnectionError(
                f"Error communicating with API: {err}"
            ) from err

        self._token = data.get("token")
        self._refresh_token = data.get("refreshToken")
        if not self._token:
            raise PranaWifiAuthError("No token received from API")

        return True

    async def refresh_token(self) -> bool:
        """Obtain an access token using the refresh token."""
        url = f"{API_BASE_URL}/auth/token"
        payload = {
            "refreshToken": self._refresh_token,
        }
        data = None

        try:
            async with self._session.post(url, json=payload, timeout=API_TIMEOUT) as response:
                if response.status != 401:
                    response.raise_for_status()
                    data = await response.json()
        except (ClientError, TimeoutError):
            pass

        if data:
            self._token = data.get("token")
            self._refresh_token = data.get("refreshToken")
            return True

        return False

    async def get_token(self, fresh: bool = False) -> str:
        """Return an access token, obtaining a new one if needed or asked for."""
        if (fresh or not self._token) and not (
            self._refresh_token and await self.refresh_token()
        ):
            await self.authenticate()
        return self._token

    async def _api_get(self, url, params):
        if not self._token and self._refresh_token:
            if not await self.refresh_token():
                await self.authenticate()
        elif not self._token and not self._refresh_token:
            await self.authenticate()

        full_url = f"{API_BASE_URL}/{url}"
        headers = {
            "Authorization": f"Bearer {self._token}",
        }

        try:
            async with self._session.get(
                full_url, params=params, headers=headers, timeout=API_TIMEOUT
            ) as response:
                if response.status == 401:
                    # Token might be expired, try to obtain one
                    # using the refresh token first, else reauthenticate
                    if not await self.refresh_token():
                        await self.authenticate()

                    headers["Authorization"] = f"Bearer {self._token}"

                    async with self._session.get(
                        full_url, params=params, headers=headers, timeout=API_TIMEOUT
                    ) as retry_response:
                        retry_response.raise_for_status()
                        data = await retry_response.json()
                else:
                    response.raise_for_status()
                    data = await response.json()
        except ClientResponseError as err:
            if err.status == 401:
                raise PranaWifiAuthError("Authentication failed") from err
            raise PranaWifiConnectionError(
                f"Error communicating with API: {err}"
            ) from err
        except (ClientError, TimeoutError) as err:
            raise PranaWifiConnectionError(
                f"Error communicating with API: {err}"
            ) from err

        return data

    async def _api_post(self, url, body):
        if not self._token and self._refresh_token:
            if not await self.refresh_token():
                await self.authenticate()
        elif not self._token and not self._refresh_token:
            await self.authenticate()

        data = None
        full_url = f"{API_BASE_URL}/{url}"
        headers = {
            "Authorization": f"Bearer {self._token}",
        }

        try:
            async with self._session.post(
                full_url, json=body, headers=headers, timeout=API_TIMEOUT
            ) as response:
                if response.status == 401:
                    # Token might be expired, try to obtain one
                    # using the refresh token first, else reauthenticate
                    if not await self.refresh_token():
                        await self.authenticate()

                    headers["Authorization"] = f"Bearer {self._token}"

                    async with self._session.post(
                        full_url, json=body, headers=headers, timeout=API_TIMEOUT
                    ) as retry_response:
                        retry_response.raise_for_status()
                        try:
                            data = await retry_response.json()
                        except ContentTypeError:
                            pass
                else:
                    response.raise_for_status()
                    try:
                        data = await response.json()
                    except ContentTypeError:
                        pass
        except ClientResponseError as err:
            if err.status == 401:
                raise PranaWifiAuthError("Authentication failed") from err
            raise PranaWifiConnectionError(
                f"Error communicating with API: {err}"
            ) from err
        except (ClientError, TimeoutError) as err:
            raise PranaWifiConnectionError(
                f"Error communicating with API: {err}"
            ) from err

        return data

    async def get_devices(self) -> list[PranaDevice]:
        params = {
            "pageSize": "0",
            "page": "10",
            "type": "",
        }
        data = await self._api_get('user/devices', params)
        devices = self._parse_devices(data)
        # Not the answer itself: it identifies the devices and their owner.
        _LOGGER.debug("Devices of the account: %s", [device.name for device in devices])
        return devices

    def _parse_devices(self, data: dict[str, Any]) -> list[PranaDevice]:
        """Parse device data from API response."""
        devices: list[PranaDevice] = []

        for device_data in data.get("data"):
            if not isinstance(device_data, dict):
                continue

            device_id = device_data.get("id").get("id")
            if not device_id:
                continue

            label = device_data.get("label")
            if not label:
                continue

            device_type = device_data.get("type", "unknown")
            if device_data.get("additionalInfo") and device_data.get("additionalInfo").get("pranaType"):
                device_type = device_data.get("additionalInfo").get("pranaType").replace("Prana", "").strip()

            devices.append(
                PranaDevice(
                    device_id=device_id,
                    name=label.strip(),
                    device_type=device_type,
                    prana_name=device_data.get("name", "unknown"),
                    additional_info=device_data.get("additionalInfo", {}),
                )
            )

        return devices

    async def button_clicked(self, device_id: str, button_number: int, args: dict[str, Any] | None = None):
        url = f"rpc/twoway/{device_id}"
        params = {
            "buttonNumber": button_number,
            **(args or {}),
        }
        _LOGGER.debug("Button of device %s…: %s", device_id[:8], params)
        return await self._api_post(url, {
            "method": "buttonClicked",
            "params": params
        })

    async def get_raw_state(self, device_id: str, keys: list[str]) -> dict[str, Any] | None:
        """Get the current raw state of a device."""
        params = {
            "keys": ",".join(keys),
        }
        data = await self._api_get(f"plugins/telemetry/DEVICE/{device_id}/values/attributes", params)
        if _LOGGER.isEnabledFor(logging.DEBUG):
            # Only the state: the other attributes identify the device.
            _LOGGER.debug(
                "State of device %s…: %s",
                device_id[:8],
                [item.get("value") for item in data or () if item.get("key") == "state"],
            )

        if data:
            ret = {}
            for item in data:
                ret[item["key"]] = {
                    "value": item["value"],
                    "last_updated": item["lastUpdateTs"],
                }
            return ret
        return None

    async def get_state(self, device_id: str) -> PranaState | None:
        """Get the current state of a device, None if the cloud has none."""
        return self._parse_state(await self.get_raw_state(device_id, ["state"]))

    async def identify(self, device: PranaDevice) -> PranaState | None:
        """Fill in the MAC and firmware version of a device and get its state."""
        data = (
            await self.get_raw_state(
                device.device_id, ["state", "mac", "fw_version", *DETAILS]
            )
            or {}
        )
        self._read_details(device, data)
        if "mac" in data:
            # Reported as "M" followed by the MAC.
            device.mac = str(data["mac"]["value"]).upper().removeprefix("M")
        if "fw_version" in data:
            device.fw_version = str(data["fw_version"]["value"])
        return self._parse_state(data)

    async def get_telemetry(self, device_id: str) -> Telemetry:
        """Get the sensor readings a device sent to the cloud last."""
        data = await self._api_get(
            f"plugins/telemetry/DEVICE/{device_id}/values/timeseries",
            {"keys": ",".join(TELEMETRY)},
        )
        if not isinstance(data, dict):
            return {}
        return parse_telemetry(
            {
                key: [
                    [item.get("ts"), item.get("value")]
                    for item in items
                    if isinstance(item, dict)
                ]
                for key, items in data.items()
                if isinstance(items, list)
            }
        )

    async def refresh_details(self, device: PranaDevice) -> None:
        """Get again what only the cloud tells about a device."""
        self._read_details(
            device, await self.get_raw_state(device.device_id, list(DETAILS)) or {}
        )

    @staticmethod
    def _read_details(device: PranaDevice, data: dict[str, Any]) -> None:
        device.wifi_rssi = _whole(data, "wifi_rssi")
        contamination = _whole(data, "filterState")
        device.filter_contamination = (
            contamination
            if contamination is not None and 0 <= contamination <= 100
            else None
        )

    def _parse_state(self, data: dict[str, Any] | None) -> PranaState | None:
        """Parse the state attribute of a device."""
        if not data or "state" not in data:
            return None
        try:
            return replace(
                parse_cloud_state(data["state"]["value"]),
                reported=data["state"]["last_updated"] / 1000,
            )
        except PranaStateError as err:
            raise PranaWifiConnectionError(str(err)) from err

