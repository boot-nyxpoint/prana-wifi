"""Select platform for prana_wifi integration."""

from __future__ import annotations

import logging

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import PranaWifiConfigEntry
from .const import DISPLAY_MODES, DOMAIN
from .coordinator import PranaCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PranaWifiConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Prana WiFi select entities from a config entry."""
    async_add_entities(
        PranaDisplay(coordinator, entry.entry_id)
        for coordinator in entry.runtime_data.coordinators.values()
    )


class PranaDisplay(CoordinatorEntity[PranaCoordinator], SelectEntity):
    """Select what the Prana device display shows."""

    _attr_has_entity_name = True
    _attr_translation_key = "display"
    _attr_options = list(DISPLAY_MODES)

    def __init__(self, coordinator: PranaCoordinator, entry_id: str) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator)
        device = coordinator.device
        self._attr_unique_id = f"{entry_id}_{device.device_id}_display"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, device.device_id)},
            "name": device.name,
            "manufacturer": "Prana",
            "model": device.device_type,
        }
        # Last known value, used when the state packet does not report the display.
        self._last_option: str | None = None
        self._update_last_option()

    def _update_last_option(self) -> None:
        if self.coordinator.data and self.coordinator.data.get("display"):
            self._last_option = self.coordinator.data["display"]

    @callback
    def _handle_coordinator_update(self) -> None:
        """Remember the reported display before writing state."""
        self._update_last_option()
        super()._handle_coordinator_update()

    @property
    def current_option(self) -> str | None:
        """Return what the display shows."""
        return self._last_option

    async def async_select_option(self, option: str) -> None:
        """Change what the display shows."""
        self._last_option = option
        self.coordinator.set_display(option)
        self.async_write_ha_state()
        await self.coordinator.client.set_display(
            self.coordinator.device.device_id, option
        )
