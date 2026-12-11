"""The Gree+ VRF integration.

Gree's multi-split (VRF) systems are reached through a cloud gateway ("云控").
The account lists the gateway *and* its indoor units as separate devices, but
all traffic is routed through the gateway mac. This module works out that
topology and builds one coordinator per indoor unit.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import time

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers import device_registry as dr
from homeassistant.util.ssl import get_default_context

from .api import (
    MQTT_PORT,
    REGIONS,
    CloudDevice,
    GreeApiError,
    GreeAuthError,
    GreeCloudApi,
)
from .cloud_mqtt import GreeMqttClient, GreeRequestError
from .const import CONF_REGION, KEY_REFRESH_COOLDOWN, LOGGER
from .coordinator import GreeGatewayCoordinator, GreeUnitCoordinator
from .entity import gateway_device_info
from .protocol import status_payload

PLATFORMS = [Platform.CLIMATE, Platform.SENSOR]

# How long to wait for the retained ``connect/<gateway>`` notices that reveal
# which indoor units each gateway serves.
TOPOLOGY_TIMEOUT = 15.0


@dataclass
class GreeVrfData:
    """Runtime objects for one Gree+ account."""

    api: GreeCloudApi
    client: GreeMqttClient
    gateways: dict[str, GreeGatewayCoordinator] = field(default_factory=dict)
    units: dict[str, GreeUnitCoordinator] = field(default_factory=dict)


type GreeVrfConfigEntry = ConfigEntry[GreeVrfData]


async def async_setup_entry(hass: HomeAssistant, entry: GreeVrfConfigEntry) -> bool:
    """Log in, discover the account's units and connect to the broker."""
    region = entry.data[CONF_REGION]
    api = GreeCloudApi(
        async_get_clientsession(hass),
        region,
        entry.data[CONF_USERNAME],
        entry.data[CONF_PASSWORD],
    )
    try:
        uid = await api.login()
        devices = await api.get_devices()
    except GreeAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except GreeApiError as err:
        raise ConfigEntryNotReady(str(err)) from err

    gateways_dev = [d for d in devices if d.is_gateway]
    units_dev = [d for d in devices if not d.is_gateway]
    if not gateways_dev:
        raise ConfigEntryNotReady(
            "no Gree cloud gateway (云控) found on this account; "
            "this integration only handles multi-split systems"
        )
    if not units_dev:
        raise ConfigEntryNotReady("the gateway reports no indoor units")

    # A single gateway serves everything; no topology discovery needed.
    if len(gateways_dev) == 1:
        for dev in units_dev:
            dev.gateway = gateways_dev[0].mac

    async def refresh_token() -> str:
        await api.login()
        assert api.token is not None
        return api.token

    assert api.token is not None
    client = GreeMqttClient(
        hass.loop,
        REGIONS[region][1],
        MQTT_PORT,
        uid,
        api.token,
        get_default_context(),
        refresh_token,
    )

    gateways: dict[str, GreeGatewayCoordinator] = {}
    for dev in gateways_dev:
        gateways[dev.mac] = GreeGatewayCoordinator(hass, entry, client, dev)

    online_seen = asyncio.Event()
    reported: set[str] = set()

    def _record_online(gateway_mac: str, payload: dict) -> None:
        """Store which indoor units a gateway reports as attached."""
        gateway = gateways.get(gateway_mac)
        if gateway is None:
            return
        children = [str(c).lower() for c in payload.get("onlineSub") or []]
        children += [str(c).lower() for c in payload.get("offlineSub") or []]
        gateway.set_online(bool(payload.get("online", 1)), children)
        # Every gateway retains its own notice. Wait for all of them: releasing
        # after the first one leaves the other gateways' units unattributed.
        reported.add(gateway_mac)
        if reported >= set(gateways):
            online_seen.set()

    client.on_online = _record_online

    try:
        await client.start()
    except GreeRequestError as err:
        raise ConfigEntryNotReady(str(err)) from err
    entry.async_on_unload(client.stop)

    # Retained online notices arrive right after subscribing.
    try:
        async with asyncio.timeout(TOPOLOGY_TIMEOUT):
            await online_seen.wait()
    except TimeoutError:
        LOGGER.warning("Gateways did not report their indoor units in time")

    async def _probe_owner(dev: CloudDevice) -> str | None:
        """Ask each gateway in turn whether it serves ``dev``.

        ``connect/<gateway>`` only lists indoor units that are currently online,
        so a unit that is switched off never appears there. A gateway answers
        ``r=200`` only for units it actually owns, which makes this the reliable
        way to place the remaining units.
        """
        for gateway_mac in gateways:
            try:
                reply = await client.request_via(
                    gateway_mac, dev.mac, status_payload(dev.mac), timeout=8
                )
            except GreeRequestError:
                continue
            if reply.get("r") == 200:
                return gateway_mac
        return None

    unresolved = [dev for dev in units_dev if not dev.gateway]
    for dev in unresolved:
        owners = [mac for mac, gw in gateways.items() if dev.mac in gw.children]
        if len(owners) == 1:
            dev.gateway = owners[0]
        elif len(gateways) == 1:
            dev.gateway = next(iter(gateways))

    strays = [dev for dev in units_dev if not dev.gateway]
    if strays:
        probed = await asyncio.gather(*(_probe_owner(dev) for dev in strays))
        for dev, owner in zip(strays, probed, strict=True):
            if owner is not None:
                LOGGER.debug("Indoor unit %s belongs to gateway %s", dev.name, owner)
                dev.gateway = owner

    for dev in units_dev:
        if not dev.gateway:
            LOGGER.warning(
                "Indoor unit %s (%s) is not served by any gateway; skipping",
                dev.name,
                dev.mac,
            )

    units: dict[str, GreeUnitCoordinator] = {
        dev.mac: GreeUnitCoordinator(hass, entry, client, dev)
        for dev in units_dev
        if dev.gateway
    }
    if not units:
        await client.stop()
        raise ConfigEntryNotReady("no indoor units could be attached to a gateway")

    # Register the gateways up front so each indoor unit can link to its parent
    # by device id. ``via_device`` (the identifier tuple) is deprecated and stops
    # working in Home Assistant 2027.8; unpacking ``DeviceInfo`` as kwargs is
    # deprecated in 2027.12, so use ``async_get_or_create_from_info``.
    device_registry = dr.async_get(hass)
    gateway_device_ids: dict[str, str] = {}
    for mac, coordinator in gateways.items():
        device = device_registry.async_get_or_create_from_info(
            config_entry_id=entry.entry_id,
            device_info=gateway_device_info(coordinator.device),
        )
        gateway_device_ids[mac] = device.id
    for coordinator in units.values():
        coordinator.gateway_device_id = gateway_device_ids.get(
            coordinator.device.gateway or ""
        )

    last_key_refresh = float("-inf")

    async def refresh_keys() -> None:
        """Re-read device keys: a gateway's key changes whenever it is re-paired."""
        nonlocal last_key_refresh
        if time.monotonic() - last_key_refresh < KEY_REFRESH_COOLDOWN:
            return
        last_key_refresh = time.monotonic()
        try:
            await api.login()
            fresh = await api.get_devices()
        except GreeApiError as err:
            LOGGER.warning("Could not refresh Gree+ device keys: %s", err)
            return
        known = {*gateways, *units}
        for dev in fresh:
            if dev.mac not in known:
                LOGGER.info("New Gree+ unit %s found; reloading", dev.name)
                hass.config_entries.async_schedule_reload(entry.entry_id)
                return
            if not dev.is_gateway:
                continue
            gateway = gateways.get(dev.mac)
            if gateway is not None and dev.key != gateway.device.key:
                LOGGER.info("Gateway %s was re-paired; using its new key", dev.name)
                client.set_gateway_key(dev.mac, dev.key)
                gateway.device = dev

    def request_key_refresh(_mac: str | None = None) -> None:
        entry.async_create_background_task(hass, refresh_keys(), "gree_vrf key refresh")

    client.on_bad_key = request_key_refresh
    for coordinator in units.values():
        coordinator.request_key_refresh = request_key_refresh

    entry.runtime_data = GreeVrfData(api, client, gateways, units)

    LOGGER.info(
        "Gree VRF ready: %d gateway(s), %d indoor unit(s)", len(gateways), len(units)
    )

    # An indoor unit that is powered off should not block setup. Refreshes run
    # concurrently; the client throttles them to a few in flight at a time.
    await asyncio.gather(
        *(coordinator.async_refresh() for coordinator in units.values()),
        return_exceptions=True,
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: GreeVrfConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
