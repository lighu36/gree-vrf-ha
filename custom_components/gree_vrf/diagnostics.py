"""Diagnostics for Gree+ VRF."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant

from . import GreeVrfConfigEntry

TO_REDACT = {CONF_PASSWORD, CONF_USERNAME, "key", "token"}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: GreeVrfConfigEntry
) -> dict[str, Any]:
    """Return redacted account and unit state."""
    data = entry.runtime_data
    return {
        "entry": async_redact_data(dict(entry.data), TO_REDACT),
        "broker_connected": data.client.connected,
        "gateways": {
            mac: {
                "device": async_redact_data(asdict(g.device), TO_REDACT),
                "online": g.online,
                "children": sorted(g.children),
                "info": g.data,
            }
            for mac, g in data.gateways.items()
        },
        "units": {
            mac: {
                "device": async_redact_data(asdict(u.device), TO_REDACT),
                "online": u.online,
                "last_update_success": u.last_update_success,
                "state": u.data,
            }
            for mac, u in data.units.items()
        },
    }
