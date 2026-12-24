"""Config flow for the prana_wifi integration."""

from __future__ import annotations

import logging
from typing import Any

from aiohttp import ClientSession
import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import PranaWifiAuthError, PranaWifiClient, PranaWifiConnectionError
from .const import CONF_DEVICES, CONF_HOSTS, DOMAIN
from .local import PranaLocalClient, PranaLocalError

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_USERNAME): str,
        vol.Required(CONF_PASSWORD): str,
    }
)


class PranaWifiConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for prana_wifi."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> PranaWifiOptionsFlow:
        """Create the options flow."""
        return PranaWifiOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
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
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )


async def _async_check_host(session: ClientSession, host: str, mac: str | None) -> str | None:
    """Return the error of a local API address, None if it is the device."""
    api = PranaLocalClient(session, host)
    try:
        await api.get_state()
        serial = await api.get_serial()
    except PranaLocalError:
        return "cannot_connect"
    if serial and mac and serial.upper() != mac:
        return "wrong_device"
    return None


class PranaWifiOptionsFlow(OptionsFlow):
    """Set the local address of devices that are not discovered."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the address of every device; no address means discovery."""
        # One field per device, named after it.
        fields: dict[str, dict[str, Any]] = {}
        for device in self.config_entry.data.get(CONF_DEVICES, []):
            name = device["name"]
            if name in fields:
                name = f"{name} ({device['device_id'][:8]})"
            fields[name] = device
        hosts: dict[str, str] = self.config_entry.options.get(CONF_HOSTS, {})

        errors: dict[str, str] = {}
        if user_input is not None:
            session = async_get_clientsession(self.hass)
            hosts = {}
            for name, device in fields.items():
                if not (host := user_input.get(name, "").strip()):
                    continue
                hosts[device["device_id"]] = host
                if error := await _async_check_host(session, host, device.get("mac")):
                    errors[name] = error
            if not errors:
                return self.async_create_entry(data={CONF_HOSTS: hosts})

        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Optional(name): str for name in fields}),
                {
                    name: hosts.get(device["device_id"], "")
                    for name, device in fields.items()
                },
            ),
            errors=errors,
        )
