"""Sensors for Gree+ VRF indoor units and their gateways."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    EntityCategory,
    UnitOfEnergy,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import GreeVrfConfigEntry
from .entity import GreeGatewayEntity, GreeUnitEntity
from .protocol import capacity, energy, humidity, offset_temperature

PARALLEL_UPDATES = 0


def _raw(value: Any) -> float | None:
    return value if isinstance(value, (int, float)) else None


@dataclass(frozen=True, kw_only=True)
class GreeSensorDescription(SensorEntityDescription):
    """Describes a sensor derived from one unit property."""

    prop: str
    convert: Callable[[Any], float | None] = offset_temperature
    # When set, the reading is only meaningful if this companion flag is truthy.
    gate_prop: str | None = None


SENSORS: tuple[GreeSensorDescription, ...] = (
    GreeSensorDescription(
        key="indoor_temperature",
        translation_key="indoor_temperature",
        prop="InTem",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
    ),
    GreeSensorDescription(
        key="indoor_humidity",
        translation_key="indoor_humidity",
        prop="InHumi",
        convert=humidity,
        device_class=SensorDeviceClass.HUMIDITY,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="%",
    ),
    GreeSensorDescription(
        key="total_energy",
        translation_key="total_energy",
        prop="TotalEle",
        convert=energy,
        gate_prop="ElcEn",
        device_class=SensorDeviceClass.ENERGY,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    GreeSensorDescription(
        key="run_time",
        translation_key="run_time",
        prop="UseTime",
        convert=_raw,
        gate_prop="UseTimeEn",
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.TOTAL_INCREASING,
        native_unit_of_measurement=UnitOfTime.HOURS,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    GreeSensorDescription(
        key="rated_capacity",
        translation_key="rated_capacity",
        prop="IDURatedCap",
        convert=capacity,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement="kW",
        icon="mdi:air-conditioner",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GreeVrfConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add sensors for every indoor unit.

    Entities are always created, even for readings a model cannot provide: an
    entity that is missing leaves an "unavailable" orphan in the registry, while
    one that reports ``unknown`` is honest and costs nothing.
    """
    async_add_entities(
        GreeSensor(coordinator, description)
        for coordinator in entry.runtime_data.units.values()
        for description in SENSORS
    )


class GreeSensor(GreeUnitEntity, SensorEntity):
    """A numeric reading reported by an indoor unit."""

    entity_description: GreeSensorDescription

    def __init__(self, coordinator, description: GreeSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> float | None:
        data = self.coordinator.data or {}
        gate = self.entity_description.gate_prop
        if gate is not None and not data.get(gate):
            # The unit does not carry this meter (ElcEn=0 means no energy
            # metering on that indoor unit); report unknown, not a fake 0.
            return None
        return self.entity_description.convert(data.get(self.entity_description.prop))


class GreeGatewaySensor(GreeGatewayEntity, SensorEntity):
    """Number of indoor units the gateway currently reports as online."""

    _attr_translation_key = "gateway_units"
    _attr_icon = "mdi:lan-connect"
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "gateway_units")

    @property
    def native_value(self) -> int:
        return len(self.coordinator.children)
