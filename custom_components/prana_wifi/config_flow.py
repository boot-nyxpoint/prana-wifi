"""Config flow for the prana_wifi integration."""

from __future__ import annotations

import logging
from typing import Any

from aiohttp import ClientSession
import voluptuous as vol

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_ADDRESS, CONF_NAME, CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .api import PranaDevice, PranaWifiAuthError, PranaWifiClient, PranaWifiConnectionError
from .ble import PranaBleError, PranaBluetooth
from .const import (
    BLUETOOTH_MANUFACTURER_ID,
    CONF_CONNECTION,
    CONF_DEVICES,
    CONF_HOSTS,
    CONNECTION_AUTO,
    CONNECTION_BLUETOOTH,
    CONNECTION_CLOUD,
    DOMAIN,
)
from .local import PranaLocalClient, PranaLocalError

_LOGGER = logging.getLogger(__name__)

STEP_ACCOUNT_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)

# Bluetooth name of a device: this, four characters for its kind, its label.
NAME_PREFIX = "PRN"
NAME_LABEL_START = 7
# Bytes at the start of the advertised manufacturer data that hold the ID of
# the device in the cloud.
DEVICE_ID_LENGTH = 16


def _is_prana(info: BluetoothServiceInfoBleak) -> bool:
    """Return whether an advertisement is the one of a Prana device."""
    return info.name.startswith(NAME_PREFIX) or (
        len(info.manufacturer_data.get(BLUETOOTH_MANUFACTURER_ID, b""))
        >= DEVICE_ID_LENGTH
    )


def _device_name(info: BluetoothServiceInfoBleak | None, address: str) -> str:
    """Return the label a device was given in the Prana app.

    Anything in range can advertise a name, and the name is shown: only its
    letters, digits and spaces are kept.
    """
    if info is not None and info.name.startswith(NAME_PREFIX):
        for text in (info.name[NAME_LABEL_START:], info.name):
            name = "".join(ch for ch in text if ch.isalnum() or ch in " -_").strip()
            if name:
                return name
    return f"Prana {address}"


def _in_account(hass: HomeAssistant, info: BluetoothServiceInfoBleak) -> bool:
    """Return whether an advertising device is one of a configured account."""
    data = info.manufacturer_data.get(BLUETOOTH_MANUFACTURER_ID, b"")
    device_id = data[:DEVICE_ID_LENGTH].hex()
    for entry in hass.config_entries.async_entries(DOMAIN):
        for stored in entry.data.get(CONF_DEVICES, []):
            if (
                stored["device_id"].replace("-", "") == device_id
                or PranaDevice(**stored).bluetooth_address == info.address
            ):
                return True
    return False


class PranaWifiConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for prana_wifi."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the flow."""
        self._address = ""
        self._name = ""

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> PranaWifiOptionsFlow:
        """Create the options flow."""
        return PranaWifiOptionsFlow()

    @classmethod
    @callback
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        """Return whether the entry has options: one of an account does."""
        return CONF_ADDRESS not in config_entry.data

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask what to set up: an account, or a device with Bluetooth only."""
        return self.async_show_menu(step_id="user", menu_options=["account", "device"])

    async def async_step_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up the devices of a Prana account."""
        errors: dict[str, str] = {}
        if user_input is not None:
            session = async_get_clientsession(self.hass)
            client = PranaWifiClient(
                session,
                user_input[CONF_USERNAME],
                user_input[CONF_PASSWORD],
            )

            try:
                await client.authenticate()
            except PranaWifiAuthError:
                errors["base"] = "invalid_auth"
            except PranaWifiConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                await self.async_set_unique_id(user_input[CONF_USERNAME].lower())
                self._abort_if_unique_id_configured()

                return self.async_create_entry(
                    title=user_input[CONF_USERNAME],
                    data=user_input,
                )

        return self.async_show_form(
            step_id="account", data_schema=STEP_ACCOUNT_DATA_SCHEMA, errors=errors
        )

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a device that was heard over Bluetooth."""
        await self.async_set_unique_id(discovery_info.address)
        self._abort_if_unique_id_configured()
        if not _is_prana(discovery_info):
            return self.async_abort(reason="not_supported")
        if _in_account(self.hass, discovery_info):
            return self.async_abort(reason="already_configured")
        self._address = discovery_info.address
        self._name = _device_name(discovery_info, self._address)
        # Hearing a device is not enough: something has to connect to it.
        if not await self._bluetooth().can_reach():
            return self.async_abort(reason="no_connection")
        self.context["title_placeholders"] = {"name": self._name}
        return await self.async_step_bluetooth_confirm()

    async def async_step_bluetooth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the setup of a discovered device."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if await self._async_connects():
                return self._create_device_entry()
            errors["base"] = "cannot_connect"
        self._set_confirm_only()
        return self.async_show_form(
            step_id="bluetooth_confirm",
            description_placeholders={"name": self._name},
            errors=errors,
        )

    async def async_step_device(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set up a device over Bluetooth: one that was heard, or by its address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._address = format_mac(user_input[CONF_ADDRESS].strip()).upper()
            await self.async_set_unique_id(self._address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            self._name = _device_name(
                bluetooth.async_last_service_info(
                    self.hass, self._address, connectable=False
                ),
                self._address,
            )
            if await self._async_connects():
                return self._create_device_entry()
            errors["base"] = "cannot_connect"

        configured = self._async_current_ids(include_ignore=False)
        heard = [
            SelectOptionDict(
                value=info.address,
                label=f"{_device_name(info, info.address)} ({info.address})",
            )
            for info in bluetooth.async_discovered_service_info(
                self.hass, connectable=False
            )
            if _is_prana(info)
            and info.address not in configured
            and not _in_account(self.hass, info)
        ]
        return self.async_show_form(
            step_id="device",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_ADDRESS): SelectSelector(
                        SelectSelectorConfig(
                            options=heard,
                            custom_value=True,
                            mode=SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
            errors=errors,
        )

    def _bluetooth(self) -> PranaBluetooth:
        return PranaBluetooth(
            self.hass, async_get_clientsession(self.hass), self._address, self._name
        )

    async def _async_connects(self) -> bool:
        """Return whether the device answers over Bluetooth."""
        link = self._bluetooth()
        try:
            await link.get_state()
        except PranaBleError as err:
            _LOGGER.debug("%s: %s", self._address, err)
            return False
        finally:
            await link.async_close()
        return True

    def _create_device_entry(self) -> ConfigFlowResult:
        return self.async_create_entry(
            title=self._name,
            data={CONF_ADDRESS: self._address, CONF_NAME: self._name},
        )


async def _async_check_host(session: ClientSession, host: str, mac: str | None) -> str | None:
    """Return the error of a local API address, None if it is the device."""
    api = PranaLocalClient(session, host)
    try:
        await api.get_state()
        info = await api.get_info()
    except PranaLocalError:
        return "cannot_connect"
    if info and info.serial and mac and info.serial.upper() != mac:
        return "wrong_device"
    return None


class PranaWifiOptionsFlow(OptionsFlow):
    """Set the connections to use, and the local address of devices not discovered."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the address of every device; no address means discovery."""
        # One field per device, named after it.
        fields: dict[str, dict[str, Any]] = {}
        for device in self.config_entry.data.get(CONF_DEVICES, []):
            name = device["name"]
            if name in fields or name == CONF_CONNECTION:
                name = f"{name} ({device['device_id'][:8]})"
            fields[name] = device
        options = self.config_entry.options
        hosts: dict[str, str] = options.get(CONF_HOSTS, {})
        connection: str = options.get(CONF_CONNECTION, CONNECTION_AUTO)

        errors: dict[str, str] = {}
        if user_input is not None:
            session = async_get_clientsession(self.hass)
            connection = user_input[CONF_CONNECTION]
            hosts = {}
            for name, device in fields.items():
                if not (host := user_input.get(name, "").strip()):
                    continue
                hosts[device["device_id"]] = host
                # An address that is not used is not checked.
                if connection == CONNECTION_AUTO and (
                    error := await _async_check_host(session, host, device.get("mac"))
                ):
                    errors[name] = error
            if not errors:
                return self.async_create_entry(
                    data={CONF_HOSTS: hosts, CONF_CONNECTION: connection}
                )

        schema: dict[vol.Marker, Any] = {
            vol.Required(CONF_CONNECTION): SelectSelector(
                SelectSelectorConfig(
                    options=[CONNECTION_AUTO, CONNECTION_BLUETOOTH, CONNECTION_CLOUD],
                    translation_key=CONF_CONNECTION,
                    mode=SelectSelectorMode.DROPDOWN,
                )
            )
        }
        schema.update({vol.Optional(name): str for name in fields})
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(schema),
                {
                    CONF_CONNECTION: connection,
                    **{
                        name: hosts.get(device["device_id"], "")
                        for name, device in fields.items()
                    },
                },
            ),
            errors=errors,
        )
