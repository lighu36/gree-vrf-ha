"""Base entity for Gree+ VRF units."""

from __future__ import annotations

from homeassistant.helpers.device_registry import (
    CONNECTION_NETWORK_MAC,
    DeviceInfo,
    format_mac,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import CloudDevice
from .const import DOMAIN
from .coordinator import GreeGatewayCoordinator, GreeUnitCoordinator


def gateway_device_info(dev: CloudDevice) -> DeviceInfo:
    """Device registry entry for a cloud gateway."""
    return DeviceInfo(
        identifiers={(DOMAIN, dev.mac)},
        connections={(CONNECTION_NETWORK_MAC, format_mac(dev.mac))},
        manufacturer="Gree",
        model="Gree cloud gateway (云控 MC31-00/F)",
        name=f"{dev.name} ({dev.mac[-4:]})",
        sw_version=dev.firmware or None,
    )


def unit_device_info(dev: CloudDevice, gateway_device_id: str | None) -> DeviceInfo:
    """Device registry entry for an indoor unit, linked to its gateway."""
    return DeviceInfo(
        identifiers={(DOMAIN, dev.mac)},
        connections={(CONNECTION_NETWORK_MAC, format_mac(dev.mac))},
        manufacturer="Gree",
        model=(
            f"Gree VRF indoor unit ({dev.model_id})"
            if dev.model_id
            else "Gree VRF indoor unit"
        ),
        name=dev.name,
        sw_version=dev.firmware or None,
        suggested_area=dev.room or None,
        via_device_id=gateway_device_id,
    )


class GreeUnitEntity(CoordinatorEntity[GreeUnitCoordinator]):
    """Common device info and availability for an indoor unit."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: GreeUnitCoordinator, key: str) -> None:
        super().__init__(coordinator)
        dev = coordinator.device
        self._attr_unique_id = f"{dev.mac}_{key}"
        self._attr_device_info = unit_device_info(dev, coordinator.gateway_device_id)

    @property
    def available(self) -> bool:
        """Unavailable when polls fail or the cloud reports the unit offline."""
        return (
            super().available
            and self.coordinator.online
            and bool(self.coordinator.data)
        )


class GreeGatewayEntity(CoordinatorEntity[GreeGatewayCoordinator]):
    """Common device info for the cloud gateway."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: GreeGatewayCoordinator, key: str) -> None:
        super().__init__(coordinator)
        dev = coordinator.device
        self._attr_unique_id = f"{dev.mac}_{key}"
        self._attr_device_info = gateway_device_info(dev)

    @property
    def available(self) -> bool:
        """Gateways stay available; their own info is static."""
        return True
