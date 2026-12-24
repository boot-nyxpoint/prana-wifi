"""API client for Prana WiFi devices."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import logging

from aiohttp import ClientError, ClientResponseError, ClientSession, ClientTimeout, ContentTypeError

from .const import API_BASE_URL, PRESET_NIGHT, PRESET_BOOST, PRESET_HEATING, PRESET_WINTER, PRESET_AUTO, PRESET_AUTO_PLUS, PRESET_BOUND
from .state import PranaState, PranaStateError, parse_cloud_state

API_TIMEOUT = ClientTimeout(total=20)

_LOGGER = logging.getLogger(__name__)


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
    # Whether the local API of the device ever answered.
    local: bool = False


class PranaWifiAuthError(Exception):
    """Exception for authentication errors."""


class PranaWifiConnectionError(Exception):
    """Exception for connection errors."""


class PranaWifiUnsupportedSpeedError(Exception):
    """Exception for unsupported speed errors."""


class PranaWifiUnsupportedPresetError(Exception):
    """Exception for unsupported speed errors."""


class PranaWifiUnsupportedBrightnessError(Exception):
    """Exception for unsupported speed errors."""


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
        _LOGGER.debug({
            "action": "get_devices",
            "data": {
                "data": data,
                "devices": devices,
            }
        })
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
        _LOGGER.debug({
            "device_id": device_id,
            "params": params,
            "action": "button_clicked",
        })
        return await self._api_post(url, {
            "method": "buttonClicked",
            "params": params
        })

    async def toggle_on_off(self, device_id: str) -> None:
        """Turn on a device."""
        _LOGGER.debug({
            "device_id": device_id,
            "action": "toggle_on_off",
        })
        return await self.button_clicked(device_id, 1)

    async def turn_on(self, device_id: str, speed: int = 1) -> None:
        """Turn on a device."""
        _LOGGER.debug({
            "device_id": device_id,
            "speed": speed,
            "action": "turn_on",
        })
        return await self.set_speed(device_id, speed)

    async def turn_off(self, device_id: str) -> None:
        """Turn off a device."""
        _LOGGER.debug({
            "device_id": device_id,
            "action": "turn_off",
        })
        return await self.set_speed(device_id, 0)

    async def set_out_speed(self, device_id: str, speed: int) -> None:
        """Set out speed for a device."""
        _LOGGER.debug({
            "device_id": device_id,
            "speed": speed,
            "action": "set_out_speed",
        })
        if speed == 0:
            return await self.button_clicked(device_id, 16)
        if 1 <= speed <= 5:
            return await self.button_clicked(device_id, 40 + speed)
        raise PranaWifiUnsupportedSpeedError("speed must be between 0 and 5")

    async def set_in_speed(self, device_id: str, speed: int) -> None:
        """Set in speed for a device."""
        _LOGGER.debug({
            "device_id": device_id,
            "speed": speed,
            "action": "set_in_speed",
        })
        if speed == 0:
            return await self.button_clicked(device_id, 13)
        if 1 <= speed <= 5:
            return await self.button_clicked(device_id, 30 + speed)
        raise PranaWifiUnsupportedSpeedError("speed must be between 0 and 5")

    async def set_speed(self, device_id: str, speed: int) -> None:
        """Set the in and out speed of a device."""
        _LOGGER.debug({
            "device_id": device_id,
            "speed": speed,
            "action": "set_speed",
        })
        if speed == 0:
            return await self.button_clicked(device_id, 10)
        if 1 <= speed <= 5:
            return await self.button_clicked(device_id, 50 + speed)
        raise PranaWifiUnsupportedSpeedError("speed must be between 0 and 5")

    async def set_preset(self, device_id: str, preset: str) -> None:
        """Set a preset mode on/off for a device."""
        _LOGGER.debug({
            "device_id": device_id,
            "preset": preset,
            "action": "set_preset",
        })
        if preset == PRESET_NIGHT:
            return await self.button_clicked(device_id, 6)
        if preset == PRESET_BOOST:
            return await self.button_clicked(device_id, 7)
        if preset == PRESET_HEATING:
            # this toggles heating on/off
            return await self.button_clicked(device_id, 5)
        if preset == PRESET_WINTER:
            # this toggles winter on/off
            return await self.button_clicked(device_id, 22)
        if preset == PRESET_AUTO:
            return await self.button_clicked(device_id, 67)
        if preset == PRESET_AUTO_PLUS:
            return await self.button_clicked(device_id, 68)
        if preset == PRESET_BOUND:
            # this toggles the lock of the in/out speeds
            return await self.toggle_lock_in_out_speeds(device_id)

        raise PranaWifiUnsupportedPresetError("preset {preset} is not supported".format(preset=preset))

    async def set_brightness(self, device_id: str, brightness: int) -> dict[str, Any] | None:
        """Set the display brightness level for a device."""
        _LOGGER.debug({
            "device_id": device_id,
            "brightness": brightness,
            "action": "set_brightness",
        })
        if 1 <= brightness <= 6:
            return await self.button_clicked(device_id, 110 + brightness)
        raise PranaWifiUnsupportedBrightnessError("brightness must be between 1 and 6")

    async def toggle_lock_in_out_speeds(self, device_id: str) -> dict[str, Any] | None:
        """Lock in/out speeds for a device."""
        _LOGGER.debug({
            "device_id": device_id,
            "action": "toggle_lock_in_out_speeds",
        })
        return await self.button_clicked(device_id, 9)

    async def get_raw_state(self, device_id: str, keys: list[str]) -> dict[str, Any] | None:
        """Get the current raw state of a device."""
        params = {
            "keys": ",".join(keys),
        }
        data = await self._api_get(f"plugins/telemetry/DEVICE/{device_id}/values/attributes", params)
        _LOGGER.debug({
            "device_id": device_id,
            "action": "get_raw_state",
            "data": data
        })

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
        data = await self.get_raw_state(device.device_id, ["state", "mac", "fw_version"]) or {}
        if "mac" in data:
            # Reported as "M" followed by the MAC.
            device.mac = str(data["mac"]["value"]).upper().removeprefix("M")
        if "fw_version" in data:
            device.fw_version = str(data["fw_version"]["value"])
        return self._parse_state(data)

    def _parse_state(self, data: dict[str, Any] | None) -> PranaState | None:
        """Parse the state attribute of a device."""
        if not data or "state" not in data:
            return None
        try:
            return parse_cloud_state(data["state"]["value"])
        except PranaStateError as err:
            raise PranaWifiConnectionError(str(err)) from err

