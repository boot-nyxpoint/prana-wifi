"""Binary sensor platform for prana_wifi integration."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import PranaWifiConfigEntry
from .coordinator import PranaCoordinator
from .entity import PranaEntity

# Contamination of the filter (percent) above which it is a problem.
FILTER_PROBLEM = 80


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PranaWifiConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Prana WiFi binary sensor entities from a config entry."""
    async_add_entities(
        PranaFilterProblem(coordinator, entry.entry_id)
        for coordinator in entry.runtime_data.coordinators.values()
        # The contamination is told by the cloud only.
        if coordinator.client is not None
    )


class PranaFilterProblem(PranaEntity, BinarySensorEntity):
    """Tells that the filter of a device is due for maintenance."""

    _attr_translation_key = "filter"
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: PranaCoordinator, entry_id: str) -> None:
        """Initialize the binary sensor entity."""
        super().__init__(coordinator, entry_id, "filter")

    @property
    def is_on(self) -> bool | None:
        """Return whether the filter is contaminated; None when not known."""
        contamination = self.coordinator.device.filter_contamination
        return None if contamination is None else contamination > FILTER_PROBLEM
