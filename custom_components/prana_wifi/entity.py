"""Base entity for prana_wifi integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PranaCoordinator

# What the Prana app calls these on a Prana Neo, by the key of the entity.
NEO_TRANSLATION_KEYS = {
    "climate": "prana_neo_climate",
    "auto_on": "auto_turbo_on",
    "auto_plus_on": "auto_comfort_on",
    "inside_t_in": "supply_t",
    "inside_t_out": "extract_t",
}


class PranaEntity(CoordinatorEntity[PranaCoordinator]):
    """Base class of the entities of a Prana device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: PranaCoordinator, entry_id: str, key: str) -> None:
        """Initialize the entity."""
        super().__init__(coordinator)
        device = coordinator.device
        self._attr_unique_id = f"{entry_id}_{device.device_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.device_id)},
            name=device.name,
            manufacturer="Prana",
            model=device.device_type or None,
            serial_number=device.mac,
            sw_version=device.fw_version,
        )
        if device.address:
            self._attr_device_info["connections"] = {
                (CONNECTION_BLUETOOTH, device.address)
            }
        if device.neo and key in NEO_TRANSLATION_KEYS:
            self._attr_translation_key = NEO_TRANSLATION_KEYS[key]
