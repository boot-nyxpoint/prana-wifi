"""Fixtures for testing."""

import asyncio
from datetime import timedelta
from copy import deepcopy
from math import log2
import re
import time
from types import SimpleNamespace
from unittest.mock import patch

from aiohttp import ClientConnectionError, ClientSession, WSMsgType
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from custom_components.prana_wifi.ble import PranaBleUnreachable, PranaBluetooth
from custom_components.prana_wifi.const import API_BASE_URL, DOMAIN

# Captured from real devices (Prana 200, firmware 49 and 47).
BIROU_ID = "3881f9d0-7407-11ef-ae73-0b498a9761e0"
BIROU_MAC = "B0B21CCF7DD4"
BIROU_HOST = "192.168.3.15"
BIROU_LOCAL = {
    "extract": {"speed": 2, "is_on": True, "max_speed": 60},
    "supply": {"speed": 2, "is_on": True, "max_speed": 60},
    "bounded": {"speed": 1, "is_on": True, "max_speed": 60},
    "bound": False,
    "heater": False,
    "auto": False,
    "auto_plus": True,
    "night": False,
    "boost": False,
    "winter": False,
    "inside_temperature": 122,
    "outside_temperature": 73,
    "outside_temperature_2": 102,
    "humidity": 84,
    "voc": 206,
    "air_pressure": 756,
    "co2": 439,
    "brightness": 5,
}
BIROU_CLOUD = (
    "C001C010C000C000C0000002C0004001400AC001C014C001C014000080000000C000000100"
    "0000809C0080760080AB00000000C681DA80CB00C70000000000000000000082EC00000000"
    "000000000000"
)
MIC_ID = "d33cd2b0-7402-11ef-ae73-0b498a9761e0"
MIC_MAC = "48E729365810"
MIC_HOST = "192.168.3.19"
MIC_LOCAL = {
    "extract": {"speed": 2, "is_on": True, "max_speed": 60},
    "supply": {"speed": 2, "is_on": True, "max_speed": 60},
    "bounded": {"speed": 0, "is_on": False, "max_speed": 60},
    "bound": False,
    "heater": False,
    "auto": True,
    "auto_plus": False,
    "winter": False,
    "inside_temperature": 170,
    "outside_temperature": 78,
    "outside_temperature_2": 134,
    "humidity": 70,
    "voc": 385,
    "air_pressure": 755,
    "co2": 406,
    "brightness": 6,
}
MIC_CLOUD = (
    "C001C020C000C000C0000001C0004000001EC001C014C001C014000080000000C000000100"
    "000080910080510080AC00000000C681A181AF00C60000000000000000000082F300000000"
    "000000000000"
)

# What the device simulator of Prana answers for a Prana Neo: none was at hand.
NEO_ID = "7c0a4e10-7402-11ef-ae73-0b498a9761e0"
NEO_MAC = "A842E3AABBCC"
NEO_HOST = "192.168.3.30"
NEO_LOCAL = {
    "supply": {"speed": 3, "is_on": True, "max_speed": 70},
    "extract": {"speed": 3, "is_on": True, "max_speed": 70},
    "bounded": {"speed": 3, "is_on": True, "max_speed": 70},
    "bound": True,
    "night": False,
    "auto": False,
    "auto_plus": False,
    "winter": False,
    "brightness": 4,
    "inside_temperature": 217,
    "outside_temperature_2": 231,
    "humidity": 48,
    "co2": 650,
    "voc": 120,
    "fresh_air_position": 0,
    "extract_position": 0,
}


# Where the bytes of a state block are.
OFFSETS = {
    "on": 1,
    "brightness": 3,
    "heating": 5,
    "night": 7,
    "boost": 9,
    "auto": 11,
    "bound": 13,
    "input_on": 19,
    "input_speed": 21,
    "output_on": 23,
    "output_speed": 25,
    "winter": 33,
    "co2_low": 53,
    "display": 90,
}


# Buttons that turn something on when it is off, and off when it is on.
TOGGLES = {
    1: "on",
    10: "on",
    13: "input_on",
    16: "output_on",
    5: "heating",
    22: "winter",
    9: "bound",
}

# Buttons that change a speed by one step: the fans, and the direction.
STEPS = {
    11: (("input", "output"), -1),
    12: (("input", "output"), 1),
    14: (("input",), 1),
    15: (("input",), -1),
    17: (("output",), 1),
    18: (("output",), -1),
}


def cloud_state(raw: str, **values: int) -> str:
    """Return a cloud state with some bytes changed, e.g. `night=1`."""
    state = bytearray.fromhex(raw)
    for name, value in values.items():
        # Blocks of newer firmware are longer.
        state = state.ljust(OFFSETS[name] + 1, b"\0")
        state[OFFSETS[name]] = value
    return state.hex().upper()


def state_of(hass: HomeAssistant, entity_id: str) -> str:
    """Return the state of an entity."""
    return hass.states.get(entity_id).state


async def call(hass: HomeAssistant, service: str, entity_id: str, **data) -> None:
    """Call an entity service."""
    domain, _, name = service.partition(".")
    await hass.services.async_call(
        domain, name, {"entity_id": entity_id} | data, blocking=True
    )


class FakeBle:
    """A Prana device answering over Bluetooth; stands in for the connection to it."""

    def __init__(self, raw: str) -> None:
        """Start in a state, given like the cloud does."""
        self.state = bytearray.fromhex(raw).ljust(128, b"\0")
        self.online = True
        self.reads = 0
        self.buttons: list[int] = []
        # Set to an event to make the device slow to take a button.
        self.hold: asyncio.Event | None = None
        # Set for a device that only has the buttons every device has.
        self.older = False

    def _check_online(self) -> None:
        if not self.online:
            raise PranaBleUnreachable("out of range")

    async def read_state(self) -> bytes:
        self._check_online()
        self.reads += 1
        return bytes(self.state)

    async def write(self, data: bytes) -> None:
        self._check_online()
        if self.hold is not None:
            await self.hold.wait()
        assert data[:3] == b"\xbe\xef\x04"
        (button,) = data[3:]
        self.buttons.append(button)
        self._press(button)

    def _press(self, button: int) -> None:
        """Change the state the way a Prana 200 was seen to do it."""
        state = self.state
        if self.older:
            # Turns off with one button and on with another, and ignores the
            # buttons that only newer devices have.
            if button in (1, 10):
                state[OFFSETS["on"]] = button == 10
                return
            if button > 30:
                return
        if button in TOGGLES:
            offset = OFFSETS[TOGGLES[button]]
            state[offset] = not state[offset]
            return
        if 90 <= button <= 100:
            state[OFFSETS["display"]] = button - 90
            return
        if 110 <= button <= 116:
            state[OFFSETS["brightness"]] = 2 ** (button - 111) if button > 110 else 0
            return
        auto = state[OFFSETS["auto"]]
        for mode in ("night", "boost", "auto"):
            state[OFFSETS[mode]] = 0
        if button in (67, 68):
            if auto != button - 66:
                state[OFFSETS["auto"]] = button - 66
        elif button == 24:
            # From manual to Auto, to Auto+ and back.
            state[OFFSETS["auto"]] = (auto + 1) % 3
        elif button == 6:
            state[OFFSETS["night"]] = 1
        elif button == 7:
            state[OFFSETS["boost"]] = 1
            state[OFFSETS["bound"]] = 1
        elif button in STEPS:
            fans, change = STEPS[button]
            state[OFFSETS["bound"]] = len(fans) == 2
            level = state[OFFSETS[f"{fans[0]}_speed"]] // 10 + change
            for fan in fans:
                state[OFFSETS[f"{fan}_speed"]] = min(max(level, 1), 6) * 10
        else:
            fans = {3: ("input",), 4: ("output",), 5: ("input", "output")}[button // 10]
            state[OFFSETS["bound"]] = len(fans) == 2
            for fan in fans:
                state[OFFSETS[f"{fan}_on"]] = 1
                state[OFFSETS[f"{fan}_speed"]] = button % 10 * 10


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(
    enable_custom_integrations, mock_async_zeroconf, enable_bluetooth
):
    """Enable custom integrations; zeroconf and Bluetooth, dependencies, are mocked."""
    return


class FakeDevice:
    """A Prana device answering the local API."""

    def __init__(self, aioclient_mock, host, state, serial=None, model=2) -> None:
        """Serve the local API on `host`; `serial` None means firmware without /info."""
        self.state = deepcopy(state)
        self.serial = serial
        self.model = model
        # What the motors of a Prana Neo did before its Fresh air or Extract mode.
        self._manual: dict | None = None
        self.online = True
        self.accept_commands = True
        self.commands: list[tuple[str, dict]] = []
        self.polls = 0
        aioclient_mock.get(f"http://{host}/getState", side_effect=self._get_state)
        aioclient_mock.get(f"http://{host}/info", side_effect=self._info)
        aioclient_mock.post(
            re.compile(f"^http://{re.escape(host)}/set"), side_effect=self._command
        )

    def _check_online(self) -> None:
        if not self.online:
            raise ClientConnectionError("device offline")

    async def _get_state(self, method, url, data):
        self._check_online()
        self.polls += 1
        return AiohttpClientMockResponse(method, url, json=self.state)

    async def _info(self, method, url, data):
        self._check_online()
        if self.serial is None:
            return AiohttpClientMockResponse(method, url, status=404, text="Nothing")
        return AiohttpClientMockResponse(
            method,
            url,
            json={
                "manufactureId": self.serial,
                "isValid": True,
                "pranaModel": self.model,
            },
        )

    async def _command(self, method, url, data):
        self._check_online()
        if not self.accept_commands:
            return AiohttpClientMockResponse(method, url, status=500, text="")
        self.commands.append((url.path, data))
        if url.path == "/setSwitch":
            self._set_switch(data["switchType"], data["value"])
        elif url.path == "/setBrightness":
            brightness = data["brightness"]
            self.state["brightness"] = int(log2(brightness)) + 1 if brightness else 0
        elif url.path == "/setSpeed":
            self._end_modes()
            self.state[data["fanType"]]["speed"] = data["speed"] // 10
        elif url.path == "/setSpeedIsOn":
            self._end_position()
            # An automatic mode starts a stopped fan again at once.
            automatic = self.state.get("auto") or self.state.get("auto_plus")
            if data["value"] or not automatic:
                self.state[data["fanType"]]["is_on"] = data["value"]
        elif url.path == "/setPosition":
            self._set_position(data["positionType"], data["value"])
        return AiohttpClientMockResponse(method, url, json={"result": "ok"})

    def _end_modes(self) -> None:
        self._end_position()
        for mode in ("auto", "auto_plus", "night", "boost"):
            if mode in self.state:
                self.state[mode] = False

    def _end_position(self) -> None:
        """End a mode of a Prana Neo: the motors do again what they did before it."""
        if self._manual is not None:
            self.state.update(self._manual, fresh_air_position=0, extract_position=0)
            self._manual = None

    def _set_position(self, mode, value) -> None:
        """Change a mode of a Prana Neo the way the simulator of Prana does."""
        self._end_modes()
        if not value:
            return
        state = self.state
        # The mode drives one motor a step above its highest speed, stops the
        # other, and the device reports that.
        self._manual = {key: state[key] for key in ("supply", "extract", "bound")}
        forced, stopped = ("supply", "extract")[:: 1 if mode == "fresh_air" else -1]
        state[forced] = {"speed": 8, "is_on": True, "max_speed": 70}
        state[stopped] = {"speed": 0, "is_on": False, "max_speed": 70}
        state["bound"] = False
        state[f"{mode}_position"] = value

    def _set_switch(self, switch, value) -> None:
        """Change a mode the way firmware 49 was seen to do it on a Prana 200."""
        state = self.state
        if switch not in state:
            return
        if switch in ("auto", "auto_plus"):
            # Toggles whatever the value, and ends the other modes.
            on = not state[switch]
            if state.get("boost"):
                state["bound"] = False
            self._end_modes()
            state[switch] = on
        elif switch in ("night", "boost"):
            # Cannot be turned off, and does not last next to an automatic mode.
            if value and not (state["auto"] or state["auto_plus"]):
                self._end_position()
                state[switch] = True
                if switch == "boost":
                    state["bound"] = True
                    state["bounded"] = {"speed": 6, "is_on": True, "max_speed": 60}
        elif switch == "bound":
            state["bound"] = value
            if not value:
                state["supply"] = dict(state["bounded"])
                state["extract"] = dict(state["bounded"])
        else:
            state[switch] = value


class FakeCloud:
    """The REST API of the Prana cloud."""

    def __init__(self, aioclient_mock) -> None:
        """Serve the cloud API, without devices."""
        self.online = True
        self.devices: dict[str, dict] = {}
        self.buttons: list[tuple[str, int]] = []
        self.state_requests = 0
        self.telemetry_requests = 0
        # Seconds ago the devices reported what the cloud has of them: their
        # state, and the readings they send every minute.
        self.age = 0
        self.readings_age = 0
        aioclient_mock.post(f"{API_BASE_URL}/auth/login", side_effect=self._login)
        aioclient_mock.get(f"{API_BASE_URL}/user/devices", side_effect=self._devices)
        aioclient_mock.get(
            re.compile(f"^{API_BASE_URL}/plugins/telemetry/DEVICE/"),
            side_effect=self._attributes,
        )
        aioclient_mock.post(re.compile(f"^{API_BASE_URL}/rpc/twoway/"), side_effect=self._rpc)

    def add(self, device_id, label, state, mac=None, fw_version=None) -> None:
        """Add a device to the account."""
        self.devices[device_id] = {"label": label, "state": state}
        if mac:
            self.devices[device_id] |= {"mac": f"M{mac}", "fw_version": fw_version}

    def _check_online(self) -> None:
        if not self.online:
            raise ClientConnectionError("no internet")

    async def _login(self, method, url, data):
        self._check_online()
        return AiohttpClientMockResponse(
            method, url, json={"token": "token", "refreshToken": "refresh"}
        )

    async def _devices(self, method, url, data):
        self._check_online()
        return AiohttpClientMockResponse(
            method,
            url,
            json={
                "data": [
                    {
                        "id": {"entityType": "DEVICE", "id": device_id},
                        "label": f"{device['label']}      ",
                        "name": "name",
                        "type": "default",
                        "additionalInfo": {"pranaType": "Prana 24V 200"},
                    }
                    for device_id, device in self.devices.items()
                ]
            },
        )

    async def _attributes(self, method, url, data):
        self._check_online()
        device = self.devices[url.parts[-3]]
        reported = (time.time() - self.age) * 1000
        if url.parts[-1] == "timeseries":
            # The readings the device sends every minute, under "telemetry".
            self.telemetry_requests += 1
            telemetry = device.get("telemetry", {})
            return AiohttpClientMockResponse(
                method,
                url,
                json={
                    key: [
                        {
                            "ts": (time.time() - self.readings_age) * 1000,
                            "value": telemetry[key],
                        }
                    ]
                    for key in url.query["keys"].split(",")
                    if key in telemetry
                },
            )
        self.state_requests += 1
        return AiohttpClientMockResponse(
            method,
            url,
            json=[
                {
                    "key": key,
                    "value": device[key],
                    "lastUpdateTs": reported,
                }
                for key in url.query["keys"].split(",")
                if key in device
            ],
        )

    async def _rpc(self, method, url, data):
        self._check_online()
        self.buttons.append((url.parts[-1], data["params"]["buttonNumber"]))
        return AiohttpClientMockResponse(method, url, json={})


class FakeCloudSocket:
    """The telemetry WebSocket of the Prana cloud."""

    def __init__(self) -> None:
        """Accept connections."""
        self.available = True
        self.open = False
        self.connections = 0
        self.commands: list[dict] = []
        self.reading_commands: list[dict] = []
        self._messages: asyncio.Queue = asyncio.Queue()

    def connect(self, url, **kwargs):
        """Stand in for ClientSession.ws_connect."""
        return self

    async def __aenter__(self):
        if not self.available:
            raise ClientConnectionError("no websocket")
        self.connections += 1
        self.open = True
        return self

    async def __aexit__(self, *exc):
        self.open = False
        return False

    async def send_json(self, data) -> None:
        self.commands.extend(data.get("attrSubCmds", ()))
        self.reading_commands.extend(data.get("tsSubCmds", ()))

    def __aiter__(self):
        return self

    async def __anext__(self):
        return await self._messages.get()

    @staticmethod
    def _active(commands: list[dict]) -> set[str]:
        devices = set()
        for command in commands:
            if command.get("unsubscribe"):
                devices.discard(command["entityId"])
            else:
                devices.add(command["entityId"])
        return devices

    @property
    def subscribed(self) -> set[str]:
        """Return the devices whose state is subscribed to."""
        return self._active(self.commands)

    @property
    def readings_subscribed(self) -> set[str]:
        """Return the devices whose sensor readings are subscribed to."""
        return self._active(self.reading_commands)

    def _deliver(self, commands: list[dict], device_id: str, data: dict) -> None:
        command = next(
            command for command in reversed(commands) if command["entityId"] == device_id
        )
        assert not command.get("unsubscribe")
        message = {"subscriptionId": command["cmdId"], "errorCode": 0, "data": data}
        self._messages.put_nowait(
            SimpleNamespace(type=WSMsgType.TEXT, json=lambda: message)
        )

    def push(self, device_id: str, state: str, age: float = 0) -> None:
        """Send a state update of a device, reported `age` seconds ago."""
        self._deliver(
            self.commands, device_id, {"state": [[(time.time() - age) * 1000, state]]}
        )

    def push_readings(self, device_id: str, age: float = 0, **readings: str) -> None:
        """Send sensor readings of a device, reported `age` seconds ago."""
        reported = (time.time() - age) * 1000
        self._deliver(
            self.reading_commands,
            device_id,
            {key: [[reported, value]] for key, value in readings.items()},
        )


class FakeDiscovery:
    """Stands in for the mDNS discovery."""

    def __init__(self) -> None:
        """Start without devices on the network."""
        self.hosts: dict[str, str] = {}
        self.waits: list[tuple[set, float]] = []
        self._listeners = {}

    async def async_start(self) -> None:
        """Do nothing."""

    async def async_stop(self) -> None:
        """Do nothing."""

    async def async_wait(self, macs, timeout) -> None:
        """Record what the setup waited for."""
        self.waits.append((macs, timeout))

    def host(self, mac):
        """Return the address of a device."""
        return self.hosts.get(mac)

    def async_listen(self, mac, update):
        """Register a listener."""
        self._listeners[mac] = update

        def remove() -> None:
            self._listeners.pop(mac, None)

        return remove

    def found(self, mac: str, host: str) -> None:
        """Announce a device on the network."""
        self.hosts[mac] = host
        if mac in self._listeners:
            self._listeners[mac](host)


@pytest.fixture
def cloud(aioclient_mock) -> FakeCloud:
    """Mock the REST API of the cloud."""
    return FakeCloud(aioclient_mock)


@pytest.fixture(autouse=True)
def socket():
    """Mock the WebSocket of the cloud."""
    fake = FakeCloudSocket()
    with patch.object(ClientSession, "ws_connect", fake.connect):
        yield fake


@pytest.fixture(autouse=True)
def discovery():
    """Mock the discovery of devices on the local network."""
    fake = FakeDiscovery()
    with patch("custom_components.prana_wifi.PranaDiscovery", lambda hass: fake):
        yield fake


@pytest.fixture(autouse=True)
def ble():
    """Mock the Bluetooth connections; maps addresses to the devices that answer."""
    devices: dict[str, FakeBle] = {}
    links = PranaBluetooth._links

    async def fake_links(self):
        if self._address in devices:
            return [devices[self._address]]
        return await links(self)

    with patch.object(PranaBluetooth, "_links", fake_links):
        yield devices


@pytest.fixture
def birou(aioclient_mock, cloud, discovery) -> FakeDevice:
    """A firmware 49 device, in the account and on the local network."""
    cloud.add(BIROU_ID, "Birou", BIROU_CLOUD, BIROU_MAC, 49)
    discovery.hosts[BIROU_MAC] = BIROU_HOST
    return FakeDevice(aioclient_mock, BIROU_HOST, BIROU_LOCAL, BIROU_MAC)


@pytest.fixture
def mic(aioclient_mock, cloud, discovery) -> FakeDevice:
    """A firmware 47 device, in the account and on the local network."""
    cloud.add(MIC_ID, "Dormitor mic", cloud_state(MIC_CLOUD, night=1), MIC_MAC, 47)
    discovery.hosts[MIC_MAC] = MIC_HOST
    return FakeDevice(aioclient_mock, MIC_HOST, MIC_LOCAL)


@pytest.fixture
def neo(aioclient_mock, cloud, discovery) -> FakeDevice:
    """A Prana Neo, in the account and on the local network."""
    # What the cloud has as the state of a Prana Neo is not known.
    cloud.add(NEO_ID, "Neo", None, NEO_MAC, 75)
    discovery.hosts[NEO_MAC] = NEO_HOST
    return FakeDevice(aioclient_mock, NEO_HOST, NEO_LOCAL, NEO_MAC, model=5)


@pytest.fixture
def setup(hass, freezer):
    """Return helpers to set up the integration and to let time pass."""

    async def settle() -> None:
        # Let the background tasks (cloud push) run as well.
        for _ in range(5):
            await asyncio.sleep(0)
            await hass.async_block_till_done()

    async def start(**entry) -> MockConfigEntry:
        entry = MockConfigEntry(
            **{
                "domain": DOMAIN,
                "unique_id": "user",
                "data": {CONF_USERNAME: "user", CONF_PASSWORD: "password"},
            }
            | entry
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await settle()
        return entry

    async def wait(seconds: int) -> None:
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass)
        await settle()

    return SimpleNamespace(start=start, wait=wait, settle=settle)
