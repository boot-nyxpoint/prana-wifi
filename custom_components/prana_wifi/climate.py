"""Climate platform for prana_wifi integration."""

from __future__ import annotations

import logging

from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
    HVACAction,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import PranaWifiConfigEntry
from .const import PRESET_NIGHT, PRESET_BOOST, PRESET_AUTO, PRESET_AUTO_PLUS
from .coordinator import PranaCoordinator
from .entity import PranaEntity

_LOGGER = logging.getLogger(__name__)

PRESET_MODES = [
    PRESET_BOOST,
    PRESET_AUTO,
    PRESET_AUTO_PLUS,
    PRESET_NIGHT,
]

# Home Assistant renamed the temperature members of climate entities, and warns
# about the old names; versions before that only know the old ones.
NATIVE_TEMPERATURES = hasattr(ClimateEntity, "native_current_temperature")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PranaWifiConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Prana WiFi climate entities from a config entry."""
    entities = [
        PranaClimate(coordinator, entry.entry_id)
        for coordinator in entry.runtime_data.coordinators.values()
    ]
    async_add_entities(entities)


class PranaClimate(PranaEntity, ClimateEntity):
    """Representation of a Prana WiFi climate device."""

    _attr_name = None
    _attr_translation_key = "prana_climate"
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.FAN_ONLY]
    _attr_supported_features = (
        ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_OFF
        | ClimateEntityFeature.TURN_ON
    )
    _enable_turn_on_off_backwards_compat = False

    def __init__(
        self,
        coordinator: PranaCoordinator,
        entry_id: str,
    ) -> None:
        """Initialize the climate entity."""
        super().__init__(coordinator, entry_id, "climate")

    @property
    def preset_modes(self) -> list[str]:
        """Get the preset modes the device has."""
        device = self.coordinator.device
        return [
            mode
            for mode in PRESET_MODES
            if (mode != PRESET_AUTO_PLUS or device.auto_plus)
            # A Prana Neo has no boost.
            and (mode != PRESET_BOOST or not device.neo)
        ]

    @property
    def _is_on(self) -> bool:
        """Determine if the climate is on."""
        return self.coordinator.data is not None and self.coordinator.data.on

    @property
    def fan_modes(self) -> list[str]:
        """Get the fan modes (speeds) the device supports."""
        return [str(speed) for speed in range(self.coordinator.max_speed + 1)]

    @property
    def fan_mode(self) -> str | None:
        """Get the fan mode (current speed) of the climate device."""
        if self.coordinator.data is None:
            return None
        return str(self.coordinator.data.input_speed)

    @property
    def preset_mode(self) -> str | None:
        """Get the preset mode of the climate device."""
        if self.coordinator.data is None:
            return None

        for mode in PRESET_MODES:
            if getattr(self.coordinator.data, mode):
                return mode

        return None

    def _inside_temperature(self) -> float | None:
        """Return the temperature of the air that comes in."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.inside_t_in

    if NATIVE_TEMPERATURES:
        _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
        native_current_temperature = property(_inside_temperature)
    else:
        _attr_temperature_unit = UnitOfTemperature.CELSIUS
        current_temperature = property(_inside_temperature)

    @property
    def current_humidity(self) -> float | None:
        """Return the current humidity level."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.humidity

    @property
    def hvac_mode(self) -> HVACMode:
        """Return the current HVAC mode."""
        return HVACMode.FAN_ONLY if self._is_on else HVACMode.OFF

    @property
    def hvac_action(self) -> HVACAction:
        """Return the current HVAC action."""
        if self._is_on:
            if self.coordinator.data.winter:
                return HVACAction.DEFROSTING
            if self.coordinator.data.heating:
                return HVACAction.PREHEATING
            return HVACAction.FAN
        return HVACAction.OFF

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Set the HVAC mode."""
        if hvac_mode == HVACMode.OFF:
            await self.coordinator.async_set_power(False)
        elif hvac_mode == HVACMode.FAN_ONLY:
            await self.coordinator.async_set_power(True)

    async def async_turn_on(self) -> None:
        """Turn on the climate device."""
        await self.async_set_hvac_mode(HVACMode.FAN_ONLY)

    async def async_turn_off(self) -> None:
        """Turn off the climate device."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        """Set the fan mode."""
        await self.coordinator.async_set_speed(int(fan_mode))

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Set the preset mode."""
        if preset_mode != self.preset_mode:
            await self.coordinator.async_set_mode(preset_mode, True)
