"""Client for the local HTTP API of Prana devices (firmware 47 and newer)."""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

from aiohttp import ClientError, ClientSession, ClientTimeout

from .state import PranaState, PranaStateError, parse_local_state

LOCAL_TIMEOUT = ClientTimeout(total=5)
# The answer of a device is a few hundred bytes; no more than this is read.
MAX_ANSWER = 16 * 1024

FAN_SUPPLY = "supply"
FAN_EXTRACT = "extract"
FAN_BOUNDED = "bounded"

# The Fresh air and the Extract mode of a Prana Neo.
POSITION_FRESH_AIR = "fresh_air"
POSITION_EXTRACT = "extract"
POSITIONS = (POSITION_FRESH_AIR, POSITION_EXTRACT)

# The `pranaModel` of a Prana Neo.
NEO_MODEL = 5


class PranaLocalError(Exception):
    """The device did not answer, or answered with an error."""

    def __init__(self, message: str, status: int | None = None) -> None:
        """Initialize the error; `status` is the HTTP status, if any."""
        super().__init__(message)
        self.status = status


@dataclass(frozen=True, slots=True)
class PranaLocalInfo:
    """What a device tells about itself."""

    # The MAC, without separators.
    serial: str | None
    neo: bool


class PranaLocalClient:
    """Client for one Prana device on the local network."""

    def __init__(self, session: ClientSession, host: str) -> None:
        """Initialize the client."""
        self.host = host
        self._session = session
        self._base_url = f"http://{host}"

    async def _request(
        self, method: str, path: str, payload: dict[str, Any] | None = None
    ) -> Any:
        try:
            async with self._session.request(
                method, self._base_url + path, json=payload, timeout=LOCAL_TIMEOUT
            ) as response:
                if response.status != 200:
                    raise PranaLocalError(
                        f"{method} {path} on {self.host}: HTTP {response.status}",
                        response.status,
                    )
                body = bytearray()
                async for chunk in response.content.iter_chunked(MAX_ANSWER):
                    body += chunk
                    if len(body) > MAX_ANSWER:
                        raise PranaLocalError(
                            f"{method} {path} on {self.host}: the answer is too long"
                        )
                # The firmware does not always send a JSON content type.
                return json.loads(body) if body.strip() else None
        except (ClientError, TimeoutError, ValueError, RecursionError) as err:
            raise PranaLocalError(f"{method} {path} on {self.host}: {err!r}") from err

    async def get_state(self) -> PranaState:
        """Get the current state of the device."""
        try:
            return parse_local_state(await self._request("GET", "/getState"))
        except PranaStateError as err:
            raise PranaLocalError(str(err)) from err

    async def get_info(self) -> PranaLocalInfo | None:
        """Get what the device tells about itself, None on firmware without `/info`."""
        try:
            info = await self._request("GET", "/info")
        except PranaLocalError as err:
            if err.status == 404:
                return None
            raise
        if not isinstance(info, dict):
            return None
        model = info.get("pranaModel")
        try:
            # A number, or a string with one ("5", "0x05").
            neo = (int(model, 0) if isinstance(model, str) else model) == NEO_MODEL
        except ValueError:
            neo = False
        serial = info.get("manufactureId")
        return PranaLocalInfo(str(serial) if serial else None, neo)

    async def set_speed(self, fan: str, speed: int) -> None:
        """Set the speed step of a fan."""
        # The device expects tenths of a step.
        await self._request("POST", "/setSpeed", {"speed": speed * 10, "fanType": fan})

    async def set_fan_on(self, fan: str, on: bool) -> None:
        """Turn a fan on or off."""
        await self._request("POST", "/setSpeedIsOn", {"value": on, "fanType": fan})

    async def set_switch(self, switch: str, on: bool) -> None:
        """Turn a mode on or off."""
        await self._request("POST", "/setSwitch", {"switchType": switch, "value": on})

    async def set_brightness(self, level: int) -> None:
        """Set the display brightness level (0-6)."""
        await self._request(
            "POST", "/setBrightness", {"brightness": 2 ** (level - 1) if level else 0}
        )

    async def set_position(self, mode: str, position: int) -> None:
        """Set the position (0-3) of a mode of a Prana Neo, one of POSITIONS; 0 ends it."""
        await self._request(
            "POST", "/setPosition", {"positionType": mode, "value": position}
        )
