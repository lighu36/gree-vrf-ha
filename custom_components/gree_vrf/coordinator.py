"""Per-unit state for Gree+ VRF indoor units.

The gateway keeps a retained snapshot on ``status/<gateway>/<unit>``, but it
never publishes a fresh one after a command. Polling is therefore the primary
update path; pushed snapshots are used when they happen to arrive.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import CloudDevice
from .cloud_mqtt import GreeMqttClient, GreeRequestError
from .const import DOMAIN, LOGGER, POLL_INTERVAL
from .protocol import command_payload, state_from_payload, status_payload


class GreeUnitCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Holds the latest known properties of one indoor unit."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: GreeMqttClient,
        device: CloudDevice,
    ) -> None:
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {device.mac}",
            update_interval=POLL_INTERVAL,
        )
        self.client = client
        self.device = device
        self.online = True
        # Filled in by async_setup_entry once the gateway is in the registry.
        self.gateway_device_id: str | None = None
        self.request_key_refresh: Callable[[], None] | None = None
        client.add_unit(device.mac, device.gateway, self._handle_message)

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            reply = await self.client.request(self.device.mac, status_payload(self.device.mac))
        except GreeRequestError as err:
            if self.request_key_refresh is not None:
                self.request_key_refresh()
            raise UpdateFailed(str(err)) from err
        state = state_from_payload(reply)
        if not state:
            raise UpdateFailed(f"unexpected status reply: {reply}")
        self.online = True
        return {**(self.data or {}), **state}

    async def async_send(self, values: dict[str, int]) -> None:
        """Set one or more properties and record what the unit acknowledged."""
        try:
            reply = await self.client.request(
                self.device.mac, command_payload(self.device.mac, values)
            )
        except GreeRequestError as err:
            raise HomeAssistantError(f"{self.device.name}: {err}") from err
        if reply.get("r") != 200:
            raise HomeAssistantError(f"{self.device.name} rejected {values}: {reply}")
        acked = state_from_payload(reply) or values
        self.async_set_updated_data({**(self.data or {}), **acked})

    @callback
    def _handle_message(self, _kind: str, payload: dict[str, Any], retained: bool) -> None:
        # A retained snapshot can be weeks old; polling supplies fresh state.
        if retained:
            return
        state = state_from_payload(payload)
        if state:
            self.online = True
            self.async_set_updated_data({**(self.data or {}), **state})


class GreeGatewayCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Holds the gateway's own info and the set of indoor units it serves."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: GreeMqttClient,
        device: CloudDevice,
    ) -> None:
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {device.mac}",
            update_interval=None,
        )
        self.client = client
        self.device = device
        self.online = True
        self.children: set[str] = set()
        client.add_gateway(device.mac, device.key, self._handle_message)

    async def _async_update_data(self) -> dict[str, Any]:
        return self.data or {}

    @callback
    def set_online(self, online: bool, children: list[str] | None = None) -> None:
        """Apply an online notice (the broker retains the latest one)."""
        changed = online != self.online
        self.online = online
        if children is not None:
            fresh = {c.lower() for c in children}
            if fresh != self.children:
                self.children = fresh
                changed = True
        if changed:
            LOGGER.debug(
                "%s online=%s children=%d", self.device.name, online, len(self.children)
            )
            self.async_update_listeners()

    @callback
    def _handle_message(self, _kind: str, payload: dict[str, Any], _retained: bool) -> None:
        if payload.get("t") == "dat":
            state = state_from_payload(payload)
            if state:
                self.async_set_updated_data({**(self.data or {}), **state})
