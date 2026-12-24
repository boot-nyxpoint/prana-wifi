"""Base entity for prana_wifi integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import PranaCoordinator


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
