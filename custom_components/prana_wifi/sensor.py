"""Sensor platform for prana_wifi integration."""

from __future__ import annotations

import logging

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfPressure,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import PranaWifiConfigEntry
from .const import (
    DOMAIN,
    PARTS_PER_BILLION,
    PARTS_PER_MILLION,
    SOURCE_BLUETOOTH,
    SOURCE_CLOUD,
    SOURCE_LOCAL,
)
from .coordinator import PranaCoordinator
from .entity import PranaEntity

_LOGGER = logging.getLogger(__name__)


# The key of a description is the PranaState field holding the value.
SENSOR_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="tvoc",
        translation_key="tvoc",
        native_unit_of_measurement=PARTS_PER_BILLION,
        device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="co2eq",
        translation_key="co2eq",
        native_unit_of_measurement=PARTS_PER_MILLION,
        device_class=SensorDeviceClass.CO2,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="humidity",
        translation_key="humidity",
        native_unit_of_measurement=PERCENTAGE,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="atm",
        translation_key="atm",
        native_unit_of_measurement=UnitOfPressure.MMHG,
        device_class=SensorDeviceClass.ATMOSPHERIC_PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="inside_t_in",
        translation_key="inside_t_in",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="inside_t_out",
        translation_key="inside_t_out",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
    SensorEntityDescription(
        key="outside_t",
        translation_key="outside_t",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
    ),
)

# Only for devices that report it, which they do over the local API.
INSIDE_T_2_DESCRIPTION = SensorEntityDescription(
    key="inside_t_2",
    translation_key="inside_t_2",
    native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    device_class=SensorDeviceClass.TEMPERATURE,
    state_class=SensorStateClass.MEASUREMENT,
)

# Probes that a Prana Neo gets a sensor for only when it reports them.
NEO_OPTIONAL = ("outside_t", "atm")

# What only the cloud tells of a device; the key is the PranaDevice field.
CLOUD_DESCRIPTIONS: tuple[SensorEntityDescription, ...] = (
    SensorEntityDescription(
        key="wifi_rssi",
        translation_key="wifi_rssi",
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    SensorEntityDescription(
        key="filter_contamination",
        translation_key="filter_contamination",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: PranaWifiConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Prana WiFi sensor entities from a config entry."""
    registry = er.async_get(hass)
    entities: list[SensorEntity] = []
    for coordinator in entry.runtime_data.coordinators.values():
        data = coordinator.data
        for description in SENSOR_DESCRIPTIONS:
            if (
                coordinator.device.neo
                and description.key in NEO_OPTIONAL
                and (data is None or getattr(data, description.key) is None)
            ):
                continue
            entities.append(PranaSensor(coordinator, entry.entry_id, description))
        entities.append(PranaConnectionSensor(coordinator, entry.entry_id))
        if coordinator.device.inside_t_2 or (
            data is not None and data.inside_t_2 is not None
        ):
            entities.append(
                PranaSensor(coordinator, entry.entry_id, INSIDE_T_2_DESCRIPTION)
            )
        if coordinator.client is not None:
            entities.extend(
                PranaCloudSensor(coordinator, entry.entry_id, description)
                for description in CLOUD_DESCRIPTIONS
            )
            # Versions 2.4.0 and 2.4.1 had this as a number without a meaning.
            if entity_id := registry.async_get_entity_id(
                "sensor",
                DOMAIN,
                f"{entry.entry_id}_{coordinator.device.device_id}_filter_state",
            ):
                registry.async_remove(entity_id)

    async_add_entities(entities)


class PranaSensor(PranaEntity, SensorEntity):
    """Representation of a Prana WiFi sensor."""

    def __init__(
        self,
        coordinator: PranaCoordinator,
        entry_id: str,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize the sensor entity."""
        super().__init__(coordinator, entry_id, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | None:
        """Return the sensor value."""
        if self.coordinator.data is None:
            return None
        return getattr(self.coordinator.data, self.entity_description.key)


class PranaConnectionSensor(PranaEntity, SensorEntity):
    """Shows whether the device is reached locally or through the cloud."""

    _attr_translation_key = "connection"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [SOURCE_LOCAL, SOURCE_BLUETOOTH, SOURCE_CLOUD]
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: PranaCoordinator, entry_id: str) -> None:
        """Initialize the sensor entity."""
        super().__init__(coordinator, entry_id, "connection")

    @property
    def native_value(self) -> str:
        """Return the connection in use."""
        return self.coordinator.source


class PranaCloudSensor(PranaEntity, SensorEntity):
    """Shows what only the cloud tells of a device, asked for once an hour."""

    def __init__(
        self,
        coordinator: PranaCoordinator,
        entry_id: str,
        description: SensorEntityDescription,
    ) -> None:
        """Initialize the sensor entity."""
        super().__init__(coordinator, entry_id, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> int | None:
        """Return what the cloud told last."""
        return getattr(self.coordinator.device, self.entity_description.key)
