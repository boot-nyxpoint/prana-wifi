"""Select platform for prana_wifi integration."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import PranaWifiConfigEntry
from .const import DISPLAY_ITEMS
from .coordinator import PranaCoordinator
from .entity import PranaEntity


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


class PranaDisplay(PranaEntity, SelectEntity):
    """Selects what the display of a Prana device shows."""

    _attr_translation_key = "display"

    def __init__(self, coordinator: PranaCoordinator, entry_id: str) -> None:
        """Initialize the select entity."""
        super().__init__(coordinator, entry_id, "display")
        self._attr_options = list(DISPLAY_ITEMS)
        self._remember()

    def _remember(self) -> None:
        """Keep the item last reported: not every state tells it."""
        data = self.coordinator.data
        if data is not None and data.display is not None:
            self._attr_current_option = data.display

    @callback
    def _handle_coordinator_update(self) -> None:
        """Handle a new state of the device."""
        self._remember()
        super()._handle_coordinator_update()

    async def async_select_option(self, option: str) -> None:
        """Change what the display shows."""
        await self.coordinator.async_set_display(option)
