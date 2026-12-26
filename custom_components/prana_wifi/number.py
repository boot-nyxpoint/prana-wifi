"""Number platform for prana_wifi integration."""

from __future__ import annotations

import logging

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import PranaWifiConfigEntry
from .coordinator import PranaCoordinator
from .entity import PranaEntity
from .local import FAN_EXTRACT, FAN_SUPPLY, POSITIONS

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PranaWifiConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Prana WiFi number entities from a config entry."""
    entities: list[NumberEntity] = []
    for coordinator in entry.runtime_data.coordinators.values():
        entities.append(PranaBrightness(coordinator, entry.entry_id))
        entities.append(PranaFanInputSpeed(coordinator, entry.entry_id))
        entities.append(PranaFanOutputSpeed(coordinator, entry.entry_id))
        if coordinator.device.neo:
            entities.extend(
                PranaPosition(coordinator, entry.entry_id, kind) for kind in POSITIONS
            )
    async_add_entities(entities)


class PranaBrightness(PranaEntity, NumberEntity):
    """Representation of a Prana WiFi display brightness control."""

    _attr_translation_key = "brightness"
    # 0 turns the display off.
    _attr_native_min_value = 0
    _attr_native_max_value = 6
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: PranaCoordinator, entry_id: str) -> None:
        """Initialize the number entity."""
        super().__init__(coordinator, entry_id, "brightness")

    @property
    def native_value(self) -> float | None:
        """Return the display brightness level."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.brightness

    async def async_set_native_value(self, value: float) -> None:
        """Set the display brightness level."""
        await self.coordinator.async_set_brightness(int(value))


class PranaFanSpeed(PranaEntity, NumberEntity):
    """Base class of the speed controls of the two fans."""

    _attr_native_min_value = 0
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    @property
    def native_max_value(self) -> float:
        """Return the highest speed the device supports."""
        return self.coordinator.max_speed


class PranaFanInputSpeed(PranaFanSpeed):
    """Representation of a Prana WiFi input speed control."""

    _attr_translation_key = "fan_input_speed"

    def __init__(self, coordinator: PranaCoordinator, entry_id: str) -> None:
        """Initialize the number entity."""
        super().__init__(coordinator, entry_id, "fan_input_speed")

    @property
    def native_value(self) -> float | None:
        """Return the input speed."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.input_speed

    async def async_set_native_value(self, value: float) -> None:
        """Set the input speed."""
        await self.coordinator.async_set_fan_speed(FAN_SUPPLY, int(value))


class PranaFanOutputSpeed(PranaFanSpeed):
    """Representation of a Prana WiFi output speed control."""

    _attr_translation_key = "fan_output_speed"

    def __init__(self, coordinator: PranaCoordinator, entry_id: str) -> None:
        """Initialize the number entity."""
        super().__init__(coordinator, entry_id, "fan_output_speed")

    @property
    def native_value(self) -> float | None:
        """Return the output speed."""
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.output_speed

    async def async_set_native_value(self, value: float) -> None:
        """Set the output speed."""
        await self.coordinator.async_set_fan_speed(FAN_EXTRACT, int(value))


class PranaPosition(PranaEntity, NumberEntity):
    """Position of the Fresh air or the Extract mode of a Prana Neo; 0 is off."""

    _attr_native_min_value = 0
    _attr_native_max_value = 3
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: PranaCoordinator, entry_id: str, kind: str) -> None:
        """Initialize the number entity; `kind` is one of POSITIONS."""
        self._kind = kind
        self._field = f"{kind}_position"
        super().__init__(coordinator, entry_id, self._field)
        self._attr_translation_key = self._field

    @property
    def available(self) -> bool:
        """Return whether the mode can be set: only the local API has it."""
        return super().available and self.native_value is not None

    @property
    def native_value(self) -> float | None:
        """Return the position."""
        data = self.coordinator.data
        return None if data is None else getattr(data, self._field)

    async def async_set_native_value(self, value: float) -> None:
        """Set the position."""
        await self.coordinator.async_set_position(self._kind, int(value))
