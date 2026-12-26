"""Test what is done about a network and a radio range that are not trusted."""

import hashlib
from ipaddress import ip_address
import logging
import re

from aiohttp import ClientSession, RequestInfo, WSServerHandshakeError, web
from multidict import CIMultiDict, CIMultiDictProxy
import pytest
from yarl import URL

from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.prana_wifi import discovery as discovery_module
from custom_components.prana_wifi.ble import PranaShellyBle
from custom_components.prana_wifi.discovery import PranaDiscovery
from custom_components.prana_wifi.local import PranaLocalClient, PranaLocalError
from custom_components.prana_wifi.state import parse_cloud_state

from .conftest import (
    BIROU_CLOUD,
    BIROU_HOST,
    BIROU_ID,
    BIROU_LOCAL,
    BIROU_MAC,
    MIC_CLOUD,
    MIC_ID,
    MIC_LOCAL,
    FakeCloudSocket,
    FakeDevice,
    state_of,
)

ANNOUNCED_HOST = "192.168.3.66"


async def test_announced_address_is_not_used_while_the_device_answers(
    hass, aioclient_mock, birou, discovery, setup, caplog
) -> None:
    """Anything can announce an address for a device, and say it is that device."""
    await setup.start()
    other = FakeDevice(aioclient_mock, ANNOUNCED_HOST, MIC_LOCAL, BIROU_MAC)

    discovery.found(BIROU_MAC, ANNOUNCED_HOST)
    await setup.settle()
    await setup.wait(10)

    assert other.polls == 0
    assert state_of(hass, "sensor.birou_connection") == "local"
    assert state_of(hass, "sensor.birou_co2_equivalent") == "439"
    assert f"not using the address {ANNOUNCED_HOST}" in caplog.text


async def test_device_moves_to_an_announced_address(
    hass, aioclient_mock, birou, discovery, setup
) -> None:
    """A device that got another address is found there."""
    await setup.start()
    birou.online = False
    FakeDevice(aioclient_mock, ANNOUNCED_HOST, BIROU_LOCAL | {"co2": 500}, BIROU_MAC)

    discovery.found(BIROU_MAC, ANNOUNCED_HOST)
    await setup.settle()

    assert state_of(hass, "sensor.birou_connection") == "local"
    assert state_of(hass, "sensor.birou_co2_equivalent") == "500"


async def test_another_device_at_the_address_is_not_used(
    hass, aioclient_mock, cloud, discovery, setup
) -> None:
    """A device that tells another serial is not read, and not commanded."""
    cloud.add(BIROU_ID, "Birou", BIROU_CLOUD, BIROU_MAC, 49)
    discovery.hosts[BIROU_MAC] = BIROU_HOST
    other = FakeDevice(aioclient_mock, BIROU_HOST, MIC_LOCAL, "AABBCCDDEEFF")

    await setup.start()

    assert state_of(hass, "sensor.birou_connection") == "cloud"
    assert state_of(hass, "sensor.birou_co2_equivalent") == str(
        parse_cloud_state(BIROU_CLOUD).co2eq
    )
    assert other.commands == []


@pytest.mark.parametrize(
    ("addresses", "host"),
    [
        (["192.168.3.15"], "192.168.3.15"),
        (["8.8.8.8"], None),
        (["127.0.0.1"], None),
        (["8.8.8.8", "10.0.0.7"], "10.0.0.7"),
    ],
)
async def test_discovery_only_takes_local_addresses(
    hass, monkeypatch, addresses, host
) -> None:
    """An announcement cannot send Home Assistant to an address anywhere."""

    class Info:
        def __init__(self, service_type, name) -> None:
            pass

        def load_from_cache(self, zeroconf) -> bool:
            return True

        def ip_addresses_by_version(self, version):
            return [ip_address(address) for address in addresses]

    monkeypatch.setattr(discovery_module, "AsyncServiceInfo", Info)
    found = PranaDiscovery(hass)

    await found._async_resolve(None, f"{BIROU_MAC}._prana._tcp.local.")

    assert found.host(BIROU_MAC) == host


async def test_long_local_answer_is_not_read(hass, aioclient_mock) -> None:
    """An answer far longer than the one of a device is given up."""
    aioclient_mock.get(f"http://{BIROU_HOST}/getState", text="[" * 100_000)
    api = PranaLocalClient(async_get_clientsession(hass), BIROU_HOST)

    with pytest.raises(PranaLocalError, match="too long"):
        await api.get_state()


async def test_cloud_token_is_not_logged(
    hass, cloud, socket, setup, caplog, monkeypatch
) -> None:
    """The address of the cloud connection holds the token: it stays out of the log."""
    cloud.add(MIC_ID, "Dormitor mic", MIC_CLOUD)
    url = URL("wss://cloud.example/api/ws?token=the-secret-token")

    async def refuse(self):
        raise WSServerHandshakeError(
            RequestInfo(url, "GET", CIMultiDictProxy(CIMultiDict()), url),
            (),
            status=401,
            message="Invalid response status",
        )

    monkeypatch.setattr(FakeCloudSocket, "__aenter__", refuse)
    caplog.set_level(logging.DEBUG, logger="custom_components.prana_wifi")

    await setup.start()

    assert "Cloud push connection failed: WSServerHandshakeError: HTTP 401" in caplog.text
    assert "the-secret-token" not in caplog.text


async def test_cloud_answers_are_not_logged(hass, birou, setup, caplog) -> None:
    """What identifies a device and its owner stays out of the debug log."""
    caplog.set_level(logging.DEBUG, logger="custom_components.prana_wifi.api")

    await setup.start()

    assert "Devices of the account: ['Birou']" in caplog.text
    assert BIROU_ID not in caplog.text
    assert BIROU_MAC not in caplog.text


@pytest.mark.usefixtures("socket_enabled")
async def test_shelly_with_a_password() -> None:
    """A Shelly device that has a password is answered its challenge."""
    realm = "shelly1minig3-aabbccddeeff"
    challenge = {
        "WWW-Authenticate": f'Digest qop="auth", realm="{realm}", nonce="1700000000", algorithm=SHA-256'
    }

    def sha(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    async def rpc(request: web.Request) -> web.Response:
        fields = dict(
            re.findall(r'(\w+)="?([^",]+)"?', request.headers.get("Authorization", ""))
        )
        # RFC 7616, as a Shelly device checks it.
        expected = fields and sha(
            ":".join(
                (
                    sha(f"admin:{realm}:secret"),
                    fields["nonce"],
                    fields["nc"],
                    fields["cnonce"],
                    "auth",
                    sha("POST:/rpc"),
                )
            )
        )
        if not fields or fields["response"] != expected:
            return web.Response(status=401, headers=challenge)
        return web.json_response({"id": 1, "result": {"conns": []}})

    app = web.Application()
    app.router.add_post("/rpc", rpc)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = runner.addresses[0][1]
    try:
        async with ClientSession() as session:
            gateway = PranaShellyBle(session, f"127.0.0.1:{port}", "AA:BB:CC:DD:EE:FF")
            assert not await gateway.can_connect()
            gateway.set_password("wrong")
            assert not await gateway.can_connect()
            gateway.set_password("secret")
            assert await gateway.can_connect()
    finally:
        await runner.cleanup()
