"""Switch platform for prana_wifi integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import logging
from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import PranaWifiConfigEntry
from .const import DOMAIN, PRESET_NIGHT, PRESET_BOOST, PRESET_HEATING, PRESET_WINTER, PRESET_AUTO, PRESET_AUTO_PLUS, PRESET_BOUND
from .coordinator import PranaCoordinator
from .entity import PranaEntity

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, kw_only=True)
class PranaSwitchEntityDescription(SwitchEntityDescription):
    """Describes a Prana switch entity."""

    # One of the PRESET_* constants; None is the power of the device.
    mode: str | None
    # Whether the device has the mode.
    supported: Callable[[PranaCoordinator], bool] = lambda coordinator: True


SWITCH_DESCRIPTIONS: tuple[PranaSwitchEntityDescription, ...] = (
    PranaSwitchEntityDescription(key="power_on", translation_key="power_on", mode=None),
    PranaSwitchEntityDescription(
        key="heating_on",
        translation_key="heating_on",
        mode=PRESET_HEATING,
        supported=lambda coordinator: not coordinator.device.neo,
    ),
    PranaSwitchEntityDescription(key="winter_on", translation_key="winter_on", mode=PRESET_WINTER),
    PranaSwitchEntityDescription(key="night_on", translation_key="night_on", mode=PRESET_NIGHT),
    PranaSwitchEntityDescription(
        key="boost_on",
        translation_key="boost_on",
        mode=PRESET_BOOST,
        supported=lambda coordinator: not coordinator.device.neo,
    ),
    PranaSwitchEntityDescription(key="auto_on", translation_key="auto_on", mode=PRESET_AUTO),
    PranaSwitchEntityDescription(
        key="auto_plus_on",
        translation_key="auto_plus_on",
        mode=PRESET_AUTO_PLUS,
        supported=lambda coordinator: coordinator.device.auto_plus,
    ),
    PranaSwitchEntityDescription(key="bound_on", translation_key="bound_on", mode=PRESET_BOUND),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PranaWifiConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Prana WiFi switch entities from a config entry."""
    registry = er.async_get(hass)
    entities: list[PranaSwitch] = []
    for coordinator in entry.runtime_data.coordinators.values():
        for description in SWITCH_DESCRIPTIONS:
            entity = PranaSwitch(coordinator, entry.entry_id, description)
            if description.supported(coordinator):
                entities.append(entity)
            elif entity_id := registry.async_get_entity_id("switch", DOMAIN, entity.unique_id):
                # Created before the device was known not to have the mode.
                registry.async_remove(entity_id)
    async_add_entities(entities)


class PranaSwitch(PranaEntity, SwitchEntity):
    """Representation of the power or a mode of a Prana WiFi device."""

    entity_description: PranaSwitchEntityDescription

    def __init__(
        self,
        coordinator: PranaCoordinator,
        entry_id: str,
        description: PranaSwitchEntityDescription,
    ) -> None:
        """Initialize the switch entity."""
        super().__init__(coordinator, entry_id, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        """Return whether the device or the mode is on."""
        data = self.coordinator.data
        if data is None:
            return None
        mode = self.entity_description.mode
        return data.on if mode is None else getattr(data, mode)

    async def _async_set(self, on: bool) -> None:
        mode = self.entity_description.mode
        if mode is None:
            await self.coordinator.async_set_power(on)
        else:
            await self.coordinator.async_set_mode(mode, on)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the entity on."""
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the entity off."""
        await self._async_set(False)
