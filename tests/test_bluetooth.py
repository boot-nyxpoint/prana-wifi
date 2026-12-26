"""Test the Bluetooth connection: between the local API and the cloud, or alone."""

from types import SimpleNamespace

from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData
from bleak.exc import BleakError
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER
from homeassistant.const import CONF_ADDRESS, CONF_NAME
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.prana_wifi.ble import (
    COMMAND_UUID,
    REQUEST_STATE,
    STATE_UUID,
    PranaBleError,
    PranaBleUnreachable,
    PranaBluetooth,
)
from custom_components.prana_wifi.const import DOMAIN
from custom_components.prana_wifi.state import parse_cloud_state

from .conftest import (
    BIROU_CLOUD,
    BIROU_ID,
    MIC_CLOUD,
    MIC_ID,
    FakeBle,
    call,
    cloud_state,
    state_of,
)

# Two above the MAC of the device.
BIROU_BLE = "B0:B2:1C:CF:7D:D6"
MIC_BLE = "48:E7:29:36:58:12"
# A device that is in no account.
OTHER_BLE = "48:E7:29:00:00:02"
OTHER_ID = "655b65e0-7402-11ef-ae73-0b498a9761e0"
SHELLY_HOST = "192.168.3.191"


def co2_of(raw: str) -> str:
    """Return what the CO2 sensor shows for a state."""
    return str(parse_cloud_state(raw).co2eq)


def advertisement(address: str, name: str, device_id: str) -> BluetoothServiceInfoBleak:
    """Return what a device advertises, as a scanner that cannot connect hears it."""
    data = {257: bytes.fromhex(device_id.replace("-", "")) + bytes([2, 0, 0, 0, 0, 0, 0, 0])}
    return BluetoothServiceInfoBleak(
        name=name,
        address=address,
        rssi=-70,
        manufacturer_data=data,
        service_data={},
        service_uuids=[],
        source="D0:CF:13:C7:0B:0A",
        device=BLEDevice(address, name, {}),
        advertisement=AdvertisementData(
            local_name=name,
            manufacturer_data=data,
            service_data={},
            service_uuids=[],
            tx_power=-127,
            rssi=-70,
            platform_data=(),
        ),
        connectable=False,
        time=0,
        tx_power=-127,
    )


async def lose_local(birou, setup) -> None:
    """Make the local API of a device fail until it is given up."""
    birou.online = False
    for _ in range(3):
        await setup.wait(10)


async def test_bluetooth_comes_before_the_cloud(hass, birou, cloud, socket, ble, setup) -> None:
    """Without the local API a device is polled over Bluetooth, then through the cloud."""
    raw = cloud_state(BIROU_CLOUD, co2_low=0xA2)
    device = ble[BIROU_BLE] = FakeBle(raw)
    await setup.start()
    assert state_of(hass, "sensor.birou_connection") == "local"
    assert device.reads == 0

    await lose_local(birou, setup)
    assert state_of(hass, "sensor.birou_connection") == "bluetooth"
    assert state_of(hass, "sensor.birou_co2_equivalent") == co2_of(raw)
    assert socket.connections == 0
    assert cloud.state_requests == 1  # at setup, for the MAC and firmware

    # Once a minute, while the local API is tried again.
    reads = device.reads
    await setup.wait(60)
    await setup.wait(60)
    assert device.reads == reads + 2
    assert state_of(hass, "sensor.birou_connection") == "bluetooth"

    device.online = False
    for _ in range(3):
        await setup.wait(60)
    assert state_of(hass, "sensor.birou_connection") == "cloud"
    # What the cloud has is from the start: older than what Bluetooth read.
    assert state_of(hass, "sensor.birou_co2_equivalent") == co2_of(raw)
    assert socket.subscribed == {BIROU_ID}
    socket.push(BIROU_ID, BIROU_CLOUD)
    await setup.settle()
    assert state_of(hass, "sensor.birou_co2_equivalent") == co2_of(BIROU_CLOUD)

    # Bluetooth is tried again after a while, and the local API all along.
    device.online = True
    for _ in range(5):
        await setup.wait(60)
    assert state_of(hass, "sensor.birou_connection") == "bluetooth"
    assert not socket.open

    birou.online = True
    await setup.wait(60)
    assert state_of(hass, "sensor.birou_connection") == "local"
    assert state_of(hass, "sensor.birou_co2_equivalent") == "439"


async def test_commands_over_bluetooth(hass, birou, cloud, ble, setup) -> None:
    """Buttons are pressed over Bluetooth, after reading what the device does."""
    device = ble[BIROU_BLE] = FakeBle(BIROU_CLOUD)
    await setup.start()
    await lose_local(birou, setup)

    await call(hass, "climate.set_fan_mode", "climate.birou", fan_mode="6")
    assert device.buttons == [56]
    assert hass.states.get("climate.birou").attributes["fan_mode"] == "6"
    assert state_of(hass, "switch.birou_bound_mode") == "on"
    assert state_of(hass, "switch.birou_auto_mode_2") == "off"

    # Bound fans keep one speed.
    device.buttons.clear()
    await call(hass, "number.set_value", "number.birou_output_speed", value=2)
    assert device.buttons == [52]
    assert state_of(hass, "number.birou_input_speed") == "2"

    device.buttons.clear()
    await call(hass, "switch.turn_off", "switch.birou_bound_mode")
    await call(hass, "number.set_value", "number.birou_output_speed", value=3)
    assert device.buttons == [9, 43]
    assert state_of(hass, "number.birou_input_speed") == "2"
    assert state_of(hass, "number.birou_output_speed") == "3"

    device.buttons.clear()
    await call(hass, "number.set_value", "number.birou_output_speed", value=0)
    await call(hass, "number.set_value", "number.birou_output_speed", value=0)
    assert device.buttons == [16]
    # A stopped fan is started before its speed is set.
    await call(hass, "number.set_value", "number.birou_output_speed", value=3)
    assert device.buttons == [16, 16, 43]

    device.buttons.clear()
    await call(hass, "number.set_value", "number.birou_display_brightness", value=0)
    await call(hass, "switch.turn_on", "switch.birou_heating_mode")
    assert device.buttons == [110, 5]
    assert state_of(hass, "number.birou_display_brightness") == "0"

    # The power button toggles: it is pressed only for a device that is on.
    device.buttons.clear()
    await call(hass, "switch.turn_off", "switch.birou_power")
    assert device.buttons == [1]
    assert state_of(hass, "switch.birou_power") == "off"
    device.state[1] = 0
    await call(hass, "switch.turn_off", "switch.birou_power")
    assert device.buttons == [1]

    assert cloud.buttons == []


async def test_night_and_boost_over_bluetooth(hass, birou, ble, setup) -> None:
    """Night and boost end with what the device did before, not with their buttons."""
    device = ble[BIROU_BLE] = FakeBle(BIROU_CLOUD)
    await setup.start()
    await lose_local(birou, setup)
    assert hass.states.get("climate.birou").attributes["preset_mode"] == "auto_plus"

    await call(hass, "switch.turn_on", "switch.birou_night_mode")
    await call(hass, "switch.turn_on", "switch.birou_night_mode")
    assert device.buttons == [6]
    assert state_of(hass, "switch.birou_auto_mode_2") == "off"

    await call(hass, "switch.turn_off", "switch.birou_night_mode")
    assert device.buttons == [6, 68]
    assert state_of(hass, "switch.birou_night_mode") == "off"
    assert state_of(hass, "switch.birou_auto_mode_2") == "on"

    # From speeds that were set by hand.
    await call(hass, "number.set_value", "number.birou_input_speed", value=4)
    await call(hass, "number.set_value", "number.birou_output_speed", value=2)
    await setup.wait(60)
    device.buttons.clear()
    await call(hass, "switch.turn_on", "switch.birou_boost_mode")
    await call(hass, "switch.turn_off", "switch.birou_boost_mode")
    assert device.buttons == [7, 54, 34, 42]
    assert state_of(hass, "switch.birou_boost_mode") == "off"
    assert state_of(hass, "switch.birou_bound_mode") == "off"
    assert state_of(hass, "number.birou_input_speed") == "4"
    assert state_of(hass, "number.birou_output_speed") == "2"

    # Night that an automatic mode shows at its lowest speed is not ours to end.
    device.state[11] = 1
    device.state[7] = 1
    await setup.wait(60)
    device.buttons.clear()
    with pytest.raises(HomeAssistantError):
        await call(hass, "switch.turn_off", "switch.birou_night_mode")
    assert device.buttons == []
    assert state_of(hass, "switch.birou_night_mode") == "on"


async def test_old_firmware_modes_over_bluetooth(hass, mic, cloud, socket, ble, setup) -> None:
    """What old firmware does not report locally comes over Bluetooth, not from the cloud."""
    device = ble[MIC_BLE] = FakeBle(cloud_state(MIC_CLOUD, auto=0, night=1))
    mic.state["auto"] = False
    await setup.start()

    assert state_of(hass, "sensor.dormitor_mic_connection") == "local"
    assert state_of(hass, "sensor.dormitor_mic_co2_equivalent") == "406"
    assert state_of(hass, "switch.dormitor_mic_night_mode") == "on"
    assert socket.connections == 0

    await call(hass, "switch.turn_off", "switch.dormitor_mic_night_mode")
    assert device.buttons == [51]
    assert state_of(hass, "switch.dormitor_mic_night_mode") == "off"

    await call(hass, "switch.turn_on", "switch.dormitor_mic_boost_mode")
    assert device.buttons == [51, 7]
    assert state_of(hass, "switch.dormitor_mic_boost_mode") == "on"

    # Read again once a minute, between the local polls.
    device.state[9] = 0
    reads = device.reads
    for _ in range(6):
        await setup.wait(10)
    assert device.reads == reads + 1
    assert state_of(hass, "switch.dormitor_mic_boost_mode") == "off"

    # Modes the firmware knows are set locally.
    await call(hass, "switch.turn_on", "switch.dormitor_mic_heating_mode")
    assert mic.commands == [("/setSwitch", {"switchType": "heater", "value": True})]
    assert cloud.buttons == []

    # Without Bluetooth the cloud takes over.
    device.online = False
    for _ in range(6):
        await setup.wait(10)
    assert state_of(hass, "sensor.dormitor_mic_connection") == "local"
    assert socket.subscribed == {MIC_ID}
    # Night was turned off since the cloud last told its state.
    assert state_of(hass, "switch.dormitor_mic_night_mode") == "off"
    socket.push(MIC_ID, cloud_state(MIC_CLOUD, auto=0, night=1))
    await setup.settle()
    assert state_of(hass, "switch.dormitor_mic_night_mode") == "on"


async def test_command_goes_through_cloud_when_bluetooth_fails(
    hass, birou, cloud, ble, setup
) -> None:
    """A command that Bluetooth does not deliver is sent through the cloud."""
    device = ble[BIROU_BLE] = FakeBle(BIROU_CLOUD)
    await setup.start()
    await lose_local(birou, setup)
    device.online = False

    await call(hass, "climate.set_fan_mode", "climate.birou", fan_mode="3")

    assert device.buttons == []
    assert cloud.buttons == [(BIROU_ID, 53)]
    assert hass.states.get("climate.birou").attributes["fan_mode"] == "3"


@pytest.mark.parametrize(
    ("connection", "source", "polls", "reads"),
    [("bluetooth", "bluetooth", 0, 1), ("cloud", "cloud", 0, 0)],
)
async def test_connection_option(
    hass, birou, cloud, ble, setup, connection, source, polls, reads
) -> None:
    """The more direct connections can be left out."""
    device = ble[BIROU_BLE] = FakeBle(BIROU_CLOUD)

    await setup.start(options={"connection": connection})

    assert state_of(hass, "sensor.birou_connection") == source
    assert (birou.polls, device.reads) == (polls, reads)
    await call(hass, "switch.turn_on", "switch.birou_heating_mode")
    assert birou.commands == []
    assert (device.buttons, cloud.buttons) == (
        ([5], []) if source == "bluetooth" else ([], [(BIROU_ID, 5)])
    )


async def test_connection_option_is_set_in_the_options(hass, birou, ble, setup) -> None:
    """Choosing another connection reloads the devices over it."""
    ble[BIROU_BLE] = FakeBle(BIROU_CLOUD)
    entry = await setup.start()
    assert state_of(hass, "sensor.birou_connection") == "local"

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {"connection": "bluetooth"}
    )
    await setup.settle()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert state_of(hass, "sensor.birou_connection") == "bluetooth"


async def test_bluetooth_only_device(hass, ble, setup) -> None:
    """A device without an account is set up by its address, and has no options."""
    device = ble[OTHER_BLE] = FakeBle(MIC_CLOUD)
    entry = await setup.start(
        unique_id=OTHER_BLE, data={CONF_ADDRESS: OTHER_BLE, CONF_NAME: "Hol"}
    )

    assert state_of(hass, "sensor.hol_connection") == "bluetooth"
    assert state_of(hass, "sensor.hol_co2_equivalent") == co2_of(MIC_CLOUD)
    assert hass.states.get("climate.hol").attributes["preset_mode"] == "auto"
    assert not entry.supports_options
    # The filter is known to the cloud only.
    assert not hass.states.async_entity_ids("binary_sensor")

    await call(hass, "climate.set_fan_mode", "climate.hol", fan_mode="2")
    assert device.buttons == [52]
    assert hass.states.get("climate.hol").attributes["fan_mode"] == "2"

    device.online = False
    with pytest.raises(HomeAssistantError):
        await call(hass, "climate.set_fan_mode", "climate.hol", fan_mode="4")
    assert hass.states.get("climate.hol").attributes["fan_mode"] == "2"
    for _ in range(3):
        await setup.wait(60)
    assert state_of(hass, "sensor.hol_co2_equivalent") == "unavailable"

    device.online = True
    for _ in range(5):
        await setup.wait(60)
    assert state_of(hass, "sensor.hol_co2_equivalent") == co2_of(MIC_CLOUD)


async def test_bluetooth_only_device_out_of_range_at_start(hass, ble, setup) -> None:
    """A device that does not answer at setup gets its entities once it does."""
    device = ble[OTHER_BLE] = FakeBle(MIC_CLOUD)
    device.online = False
    await setup.start(unique_id=OTHER_BLE, data={CONF_ADDRESS: OTHER_BLE, CONF_NAME: "Hol"})
    assert state_of(hass, "sensor.hol_co2_equivalent") == "unavailable"

    device.online = True
    for _ in range(6):
        await setup.wait(60)

    assert state_of(hass, "sensor.hol_co2_equivalent") == co2_of(MIC_CLOUD)


async def test_flow_account(hass, cloud) -> None:
    """An account is one of the two things to set up."""
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert flow["type"] is FlowResultType.MENU

    flow = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"next_step_id": "account"}
    )
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"username": "User", "password": "password"}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "user"


async def test_flow_device_by_address(hass, ble) -> None:
    """A Bluetooth device is set up by its address, once it answers."""
    device = ble[OTHER_BLE] = FakeBle(MIC_CLOUD)
    device.online = False
    flow = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    flow = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {"next_step_id": "device"}
    )

    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_ADDRESS: OTHER_BLE.lower()}
    )
    assert result["errors"] == {"base": "cannot_connect"}

    device.online = True
    result = await hass.config_entries.flow.async_configure(
        flow["flow_id"], {CONF_ADDRESS: OTHER_BLE.lower()}
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == OTHER_BLE
    assert result["data"] == {CONF_ADDRESS: OTHER_BLE, CONF_NAME: f"Prana {OTHER_BLE}"}


async def test_flow_discovered_device(hass, ble) -> None:
    """A device heard over Bluetooth is offered under the name it was given."""
    ble[OTHER_BLE] = FakeBle(MIC_CLOUD)

    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_BLUETOOTH},
        data=advertisement(OTHER_BLE, "PRNAQaqHol     ", OTHER_ID),
    )
    assert flow["step_id"] == "bluetooth_confirm"
    assert flow["description_placeholders"] == {"name": "Hol"}

    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Hol"
    assert result["data"] == {CONF_ADDRESS: OTHER_BLE, CONF_NAME: "Hol"}
    assert state_of(hass, "sensor.hol_connection") == "bluetooth"


async def test_flow_shows_a_discovered_name_as_plain_text(hass, ble) -> None:
    """Anything in range can advertise a name: no markup of it is shown."""
    ble[OTHER_BLE] = FakeBle(MIC_CLOUD)

    flow = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_BLUETOOTH},
        data=advertisement(OTHER_BLE, "PRNAQaq[Hol](http://x.y)", OTHER_ID),
    )
    assert flow["description_placeholders"] == {"name": "Holhttpxy"}


@pytest.mark.parametrize(
    ("address", "name", "device_id"),
    [
        # Known by the ID it advertises, or by its address alone.
        (OTHER_BLE, "PRNAQaqBirou", BIROU_ID),
        (BIROU_BLE, BIROU_BLE, OTHER_ID),
    ],
)
async def test_flow_skips_device_of_an_account(
    hass, birou, ble, setup, address, name, device_id
) -> None:
    """A device that an account covers is not offered a second time."""
    ble[address] = FakeBle(BIROU_CLOUD)
    await setup.start()

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_BLUETOOTH},
        data=advertisement(address, name, device_id),
    )

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "already_configured")


async def test_flow_skips_device_nothing_connects_to(hass) -> None:
    """A device that is only heard cannot be set up."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_BLUETOOTH},
        data=advertisement(OTHER_BLE, "PRNAQaqHol", OTHER_ID),
    )

    assert (result["type"], result["reason"]) == (FlowResultType.ABORT, "no_connection")


class FakeShelly:
    """A Shelly device that connects to Bluetooth devices for its local API."""

    def __init__(self, aioclient_mock, device: FakeBle | None, client: bool = True) -> None:
        """Serve the API; `device` is the Prana device in range, if any."""
        self.device = device
        self.client = client
        self.calls: list[tuple[str, dict]] = []
        aioclient_mock.post(f"http://{SHELLY_HOST}/rpc", side_effect=self._rpc)

    async def _rpc(self, method, url, data):
        self.calls.append((data["method"], data["params"]))
        try:
            reply = {"result": await self._call(data["method"], data["params"])}
        except PranaBleUnreachable:
            reply = {"error": {"code": -1, "message": "Connection failed"}}
        except KeyError:
            reply = {"error": {"code": 404, "message": "No handler"}}
        return AiohttpClientMockResponse(method, url, json={"id": data["id"]} | reply)

    async def _call(self, method: str, params: dict):
        if not self.client or not method.startswith("BLE.Client."):
            raise KeyError(method)
        if method == "BLE.Client.ListConnections":
            return {"conns": []}
        if method == "BLE.Client.Disconnect":
            return None
        if self.device is None:
            raise PranaBleUnreachable
        assert (params["addr"], params.get("svc", "baba")) == (OTHER_BLE.lower(), "baba")
        if method == "BLE.Client.Connect":
            self.device._check_online()
            return {"addr": params["addr"], "flags": ["connected"]}
        if method == "BLE.Client.Read":
            assert params["chr"] == "ccce"
            return {"data": (await self.device.read_state()).hex()}
        assert (method, params["chr"]) == ("BLE.Client.Write", "cccc")
        await self.device.write(bytes.fromhex(params["data"]))
        return None


@pytest.fixture
def through_shelly(hass, monkeypatch) -> PranaBluetooth:
    """A Bluetooth connection for which one Shelly device hears the Prana device."""
    monkeypatch.setattr(PranaBluetooth, "_shelly_hosts", lambda self: [(SHELLY_HOST, None)])
    return PranaBluetooth(hass, async_get_clientsession(hass), OTHER_BLE, "Hol")


async def test_shelly_gateway(hass, aioclient_mock, through_shelly) -> None:
    """A Shelly device reads the state and presses the buttons."""
    device = FakeBle(BIROU_CLOUD)
    shelly = FakeShelly(aioclient_mock, device)

    assert await through_shelly.can_reach()
    state = await through_shelly.get_state()
    await through_shelly.press(116)

    assert (state.co2eq, state.auto_plus) == (parse_cloud_state(BIROU_CLOUD).co2eq, True)
    assert device.buttons == [116]
    assert (await through_shelly.get_state()).brightness == 6
    # Connected for a few seconds only, to leave the device to the Prana app.
    connects = [params for method, params in shelly.calls if method == "BLE.Client.Connect"]
    assert connects[0] == {"addr": OTHER_BLE.lower(), "idle_timeout_ms": 5000}


async def test_shelly_gateway_does_not_reach_device(hass, aioclient_mock, through_shelly) -> None:
    """A failed connection is given up, or the Shelly device goes on trying."""
    shelly = FakeShelly(aioclient_mock, None)

    with pytest.raises(PranaBleError):
        await through_shelly.get_state()

    assert shelly.calls[-1] == ("BLE.Client.Disconnect", {"addr": OTHER_BLE.lower()})


async def test_shelly_without_bluetooth_client(hass, aioclient_mock, through_shelly) -> None:
    """A Shelly device on older firmware is asked once, and not used."""
    shelly = FakeShelly(aioclient_mock, FakeBle(BIROU_CLOUD), client=False)

    assert not await through_shelly.can_reach()
    with pytest.raises(PranaBleError):
        await through_shelly.get_state()

    assert shelly.calls == [("BLE.Client.ListConnections", {})]



class FakeBleakClient:
    """A connection of a Bluetooth adapter to a Prana device."""

    def __init__(self, device: FakeBle, readable: bool) -> None:
        """Connect; a device that is not `readable` only notifies its state."""
        self.device = device
        self.is_connected = True
        self.fails = False
        self.services = SimpleNamespace(
            get_characteristic=lambda uuid: (
                object() if readable and uuid == STATE_UUID else None
            )
        )
        self._notify = None

    async def read_gatt_char(self, uuid: str) -> bytearray:
        assert uuid == STATE_UUID
        if self.fails:
            raise BleakError("disconnected")
        return bytearray(await self.device.read_state())

    async def write_gatt_char(self, uuid: str, data: bytes, response: bool) -> None:
        assert (uuid, response) == (COMMAND_UUID, True)
        if data != REQUEST_STATE:
            await self.device.write(data)
            return
        # The state follows a header, in more than one notification.
        packet = bytes(9) + await self.device.read_state()
        for start in range(0, len(packet), 20):
            self._notify(None, bytearray(packet[start : start + 20]))

    async def start_notify(self, uuid: str, notified) -> None:
        assert uuid == COMMAND_UUID
        self._notify = notified

    async def stop_notify(self, uuid: str) -> None:
        self._notify = None

    async def disconnect(self) -> None:
        self.is_connected = False


@pytest.fixture
def adapter(hass, monkeypatch):
    """A Bluetooth adapter in range of a device; returns how to put the device there."""

    def place(device: FakeBle, readable: bool = True) -> list[FakeBleakClient]:
        clients: list[FakeBleakClient] = []

        async def establish_connection(client_class, ble_device, name) -> FakeBleakClient:
            assert ble_device.address == OTHER_BLE
            clients.append(FakeBleakClient(device, readable))
            return clients[-1]

        monkeypatch.setattr(
            "custom_components.prana_wifi.ble.establish_connection", establish_connection
        )
        monkeypatch.setattr(
            bluetooth,
            "async_ble_device_from_address",
            lambda hass, address, connectable: BLEDevice(address, "PRN", {}),
        )
        return clients

    return place


async def test_adapter(hass, adapter, setup) -> None:
    """An adapter reads the state and presses the buttons, over one short connection."""
    device = FakeBle(BIROU_CLOUD)
    clients = adapter(device)
    link = PranaBluetooth(hass, async_get_clientsession(hass), OTHER_BLE, "Hol")

    assert await link.can_reach()
    state = await link.get_state()
    await link.press(116)

    assert (state.co2eq, state.auto_plus) == (parse_cloud_state(BIROU_CLOUD).co2eq, True)
    assert device.buttons == [116]
    assert (await link.get_state()).brightness == 6
    assert [client.is_connected for client in clients] == [True]

    # Let go of the device, for the Prana app and for other adapters.
    await setup.wait(5)
    assert [client.is_connected for client in clients] == [False]
    assert (await link.get_state()).brightness == 6
    assert [client.is_connected for client in clients] == [False, True]
    await link.async_close()
    assert [client.is_connected for client in clients] == [False, False]


async def test_adapter_device_that_notifies_its_state(hass, adapter) -> None:
    """A device without the state characteristic is asked to notify its state."""
    adapter(FakeBle(cloud_state(BIROU_CLOUD, night=1)), readable=False)
    link = PranaBluetooth(hass, async_get_clientsession(hass), OTHER_BLE, "Hol")

    state = await link.get_state()

    assert (state.co2eq, state.night) == (parse_cloud_state(BIROU_CLOUD).co2eq, True)
    await link.async_close()


async def test_adapter_connection_that_breaks(hass, adapter) -> None:
    """A connection that fails is dropped, and made again for the next read."""
    clients = adapter(FakeBle(BIROU_CLOUD))
    link = PranaBluetooth(hass, async_get_clientsession(hass), OTHER_BLE, "Hol")
    await link.get_state()
    clients[0].fails = True

    with pytest.raises(PranaBleError):
        await link.get_state()

    assert [client.is_connected for client in clients] == [False]
    assert (await link.get_state()).brightness == 5
    assert [client.is_connected for client in clients] == [False, True]
    await link.async_close()


@pytest.fixture
async def older(hass, ble, setup, monkeypatch) -> FakeBle:
    """A device with Bluetooth only, that has no buttons but the ones every device has."""
    monkeypatch.setattr("custom_components.prana_wifi.coordinator.FOLLOW_DELAY", 0)
    device = ble[OTHER_BLE] = FakeBle(MIC_CLOUD)
    device.older = True
    await setup.start(unique_id=OTHER_BLE, data={CONF_ADDRESS: OTHER_BLE, CONF_NAME: "Hol"})
    return device


async def test_older_device_speeds(hass, older) -> None:
    """A speed that is not taken at once is reached one step at a time."""
    await call(hass, "climate.set_fan_mode", "climate.hol", fan_mode="4")
    assert older.buttons == [54, 12, 12]
    assert hass.states.get("climate.hol").attributes["fan_mode"] == "4"
    assert state_of(hass, "number.hol_output_speed") == "4"

    # Bound fans keep one speed.
    older.buttons.clear()
    await call(hass, "number.set_value", "number.hol_output_speed", value=2)
    assert older.buttons == [52, 11, 11]
    assert state_of(hass, "number.hol_input_speed") == "2"

    older.buttons.clear()
    await call(hass, "switch.turn_off", "switch.hol_bound_mode")
    await call(hass, "number.set_value", "number.hol_output_speed", value=3)
    assert older.buttons == [9, 43, 17]
    assert state_of(hass, "number.hol_input_speed") == "2"
    assert state_of(hass, "number.hol_output_speed") == "3"

    # A stopped fan is started first.
    older.buttons.clear()
    await call(hass, "number.set_value", "number.hol_input_speed", value=0)
    await call(hass, "number.set_value", "number.hol_input_speed", value=3)
    assert older.buttons == [13, 13, 33, 14]
    assert state_of(hass, "number.hol_input_speed") == "3"


async def test_older_device_automatic_modes(hass, older) -> None:
    """One button goes from manual to Auto, to Auto+ and back."""
    assert hass.states.get("climate.hol").attributes["preset_mode"] == "auto"

    await call(hass, "climate.set_preset_mode", "climate.hol", preset_mode="auto_plus")
    assert older.buttons == [68, 24]
    assert hass.states.get("climate.hol").attributes["preset_mode"] == "auto_plus"

    # Off is manual, not the other automatic mode.
    older.buttons.clear()
    await call(hass, "switch.turn_off", "switch.hol_auto_mode_2")
    assert older.buttons == [68, 24]
    assert hass.states.get("climate.hol").attributes["preset_mode"] is None

    older.buttons.clear()
    await call(hass, "switch.turn_on", "switch.hol_auto_mode_2")
    assert older.buttons == [68, 24, 24]
    assert state_of(hass, "switch.hol_auto_mode_2") == "on"


async def test_older_device_power(hass, older) -> None:
    """An older device has one button to turn off and another to turn on."""
    await call(hass, "switch.turn_off", "switch.hol_power")
    assert older.buttons == [1]
    assert state_of(hass, "climate.hol") == "off"

    await call(hass, "switch.turn_on", "switch.hol_power")
    assert older.buttons == [1, 10]
    assert state_of(hass, "climate.hol") == "fan_only"
    # A device that is in no account has nothing the cloud tells.
    assert hass.states.get("sensor.hol_wi_fi_signal") is None


async def test_button_that_changes_nothing_is_not_pressed_again(hass, older) -> None:
    """A device that has no automatic mode is not pressed buttons for it over and over."""
    press = older._press
    older._press = lambda button: None if button == 24 else press(button)
    await call(hass, "switch.turn_on", "switch.hol_auto_mode_2")
    assert older.buttons == [68, 24]
    assert state_of(hass, "switch.hol_auto_mode_2") == "off"


async def test_command_is_not_repeated_when_it_cannot_be_checked(
    hass, birou, cloud, ble, setup
) -> None:
    """A button that was pressed is not pressed again through the cloud."""
    device = ble[BIROU_BLE] = FakeBle(BIROU_CLOUD)
    await setup.start()
    await lose_local(birou, setup)
    press = device._press

    def press_and_go(button: int) -> None:
        press(button)
        device.online = False

    device._press = press_and_go
    await call(hass, "switch.turn_on", "switch.birou_auto_mode")

    assert device.buttons == [67]
    assert cloud.buttons == []
