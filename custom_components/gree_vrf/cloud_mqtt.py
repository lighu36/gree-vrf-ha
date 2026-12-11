"""MQTT session with Gree's regional broker, for a VRF / multi-split account.

One session per account. Traffic is routed through the cloud gateway:

    publish  request/<gateway_mac>          (payload names the indoor unit)
    subscribe response/<gateway_mac>/#
              status/<gateway_mac>/#        (retained full snapshots)
              connect/<gateway_mac>         (online notice + children list)
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
import json
import logging
import secrets
import ssl
from typing import Any

import paho.mqtt.client as mqtt

from .protocol import GENERIC_KEY, build_envelope, decrypt_pack

_LOGGER = logging.getLogger(__name__)

_AUTH_FAILURES = {"Bad user name or password", "Not authorized"}

type MessageHandler = Callable[[str, dict[str, Any], bool], None]


class GreeRequestError(Exception):
    """A request to a unit failed or timed out."""


class GreeMqttClient:
    """One broker session per account, shared by every gateway and indoor unit."""

    # The gateway is a small embedded device: a burst of requests makes it drop
    # replies, so requests are throttled to a few in flight at a time.
    MAX_IN_FLIGHT = 3

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        host: str,
        port: int,
        uid: int,
        token: str,
        ssl_context: ssl.SSLContext,
        refresh_token: Callable[[], Awaitable[str]],
    ) -> None:
        self._loop = loop
        self._host = host
        self._port = port
        self._uid = uid
        self._refresh_token = refresh_token
        self.on_bad_key: Callable[[str], None] | None = None
        self.on_online: Callable[[str, dict[str, Any]], None] | None = None
        # gateway mac -> key
        self._keys: dict[str, bytes] = {}
        # indoor unit mac -> (gateway mac, handler)
        self._units: dict[str, tuple[str, MessageHandler]] = {}
        # gateway mac -> own handler
        self._gateways: dict[str, MessageHandler] = {}
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._connected = asyncio.Event()
        self._refreshing = False
        self._closing = False
        # Created lazily so the client can be built outside a running loop.
        self._throttle: asyncio.Semaphore | None = None

        self._client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"app_{secrets.token_hex(8)}",
            protocol=mqtt.MQTTv311,
            clean_session=True,
        )
        self._client.username_pw_set(str(uid), token)
        self._client.tls_set_context(ssl_context)
        self._client.reconnect_delay_set(min_delay=2, max_delay=120)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message

    @property
    def connected(self) -> bool:
        """Whether the broker session is up."""
        return self._connected.is_set()

    def add_gateway(self, mac: str, key: str, handler: MessageHandler) -> None:
        """Register a cloud gateway and the handler for its own status."""
        self._keys[mac] = key.encode()
        self._gateways[mac] = handler

    def add_unit(self, mac: str, gateway: str, handler: MessageHandler) -> None:
        """Register an indoor unit served by ``gateway``."""
        self._units[mac] = (gateway, handler)

    def set_gateway_key(self, mac: str, key: str) -> None:
        """Replace a gateway key (it changes whenever it is re-paired)."""
        self._keys[mac] = key.encode()

    def gateway_of(self, mac: str) -> str | None:
        """Return the gateway serving ``mac`` (a gateway maps to itself)."""
        if mac in self._gateways:
            return mac
        unit = self._units.get(mac)
        return unit[0] if unit else None

    async def start(self, timeout: float = 20) -> None:
        """Connect to the broker and wait for the first session."""
        self._client.connect_async(self._host, self._port, keepalive=60)
        self._client.loop_start()
        try:
            async with asyncio.timeout(timeout):
                await self._connected.wait()
        except TimeoutError as err:
            await self.stop()
            raise GreeRequestError(f"could not connect to {self._host}:{self._port}") from err

    async def stop(self) -> None:
        """Disconnect and stop the network thread."""
        self._closing = True
        self._client.disconnect()
        await self._loop.run_in_executor(None, self._client.loop_stop)
        for fut in self._pending.values():
            if not fut.done():
                fut.cancel()
        self._pending.clear()

    async def request(
        self, mac: str, payload: dict[str, Any], timeout: float = 12
    ) -> dict[str, Any]:
        """Send ``payload`` (addressed to ``mac``) through its gateway and return the reply."""
        gateway = self.gateway_of(mac)
        if gateway is None:
            raise GreeRequestError(f"{mac} is not served by any known gateway")
        return await self.request_via(gateway, mac, payload, timeout)

    async def request_via(
        self,
        gateway: str,
        mac: str,
        payload: dict[str, Any],
        timeout: float = 12,
    ) -> dict[str, Any]:
        """Send ``payload`` to ``mac`` through a *specific* gateway.

        Used while the topology is still unknown: a gateway answers ``r=200``
        only for indoor units it actually serves.
        """
        if not self._connected.is_set():
            raise GreeRequestError("not connected to the Gree broker")
        key = self._keys.get(gateway)
        if key is None:
            raise GreeRequestError(f"no key for gateway {gateway}")

        envelope = json.loads(build_envelope(mac, self._uid, key, payload))
        cid = envelope["cid"]
        fut: asyncio.Future[dict[str, Any]] = self._loop.create_future()
        self._pending[cid] = fut
        if self._throttle is None:
            self._throttle = asyncio.Semaphore(self.MAX_IN_FLIGHT)
        try:
            async with self._throttle:
                info = self._client.publish(
                    f"request/{gateway}",
                    json.dumps(envelope, separators=(",", ":")),
                    qos=1,
                )
                if info.rc != mqtt.MQTT_ERR_SUCCESS:
                    raise GreeRequestError(f"publish failed: {mqtt.error_string(info.rc)}")
                async with asyncio.timeout(timeout):
                    return await fut
        except TimeoutError as err:
            raise GreeRequestError(f"no reply from {mac} within {timeout}s") from err
        finally:
            self._pending.pop(cid, None)

    # paho callbacks run on paho's network thread; hop onto the event loop.

    def _on_connect(
        self, client: mqtt.Client, userdata: Any, flags: Any, reason: Any, props: Any
    ) -> None:
        if reason.is_failure:
            _LOGGER.warning("Gree broker refused the connection: %s", reason)
            if str(reason) in _AUTH_FAILURES:
                self._loop.call_soon_threadsafe(self._schedule_token_refresh)
            return
        topics: list[tuple[str, int]] = []
        for gateway in self._gateways:
            topics += [
                (f"response/{gateway}/#", 1),
                (f"status/{gateway}/#", 1),
                (f"status/{gateway}", 1),
                (f"connect/{gateway}", 1),
            ]
        if topics:
            client.subscribe(topics)
        _LOGGER.debug(
            "Connected to %s, subscribed for %d gateway(s)", self._host, len(self._gateways)
        )
        self._loop.call_soon_threadsafe(self._connected.set)

    def _on_disconnect(
        self, client: mqtt.Client, userdata: Any, flags: Any, reason: Any, props: Any
    ) -> None:
        self._loop.call_soon_threadsafe(self._connected.clear)
        if not self._closing:
            _LOGGER.info("Disconnected from the Gree broker (%s); paho will reconnect", reason)

    def _on_message(self, client: mqtt.Client, userdata: Any, msg: mqtt.MQTTMessage) -> None:
        self._loop.call_soon_threadsafe(self._dispatch, msg.topic, msg.payload, msg.retain)

    def _schedule_token_refresh(self) -> None:
        if self._refreshing or self._closing:
            return
        self._refreshing = True
        self._loop.create_task(self._do_token_refresh(), name="gree_vrf token refresh")

    async def _do_token_refresh(self) -> None:
        try:
            token = await self._refresh_token()
        except Exception:
            _LOGGER.exception("Could not refresh the Gree+ login")
            return
        finally:
            self._refreshing = False
        self._client.username_pw_set(str(self._uid), token)
        _LOGGER.info("Refreshed Gree+ login; reconnecting")

    def _dispatch(self, topic: str, raw: bytes, retained: bool) -> None:
        parts = topic.split("/")
        if len(parts) < 2:
            return
        kind, gateway = parts[0], parts[1]
        if gateway not in self._gateways:
            return

        try:
            envelope = json.loads(raw)
            key = GENERIC_KEY if kind == "connect" else self._keys[gateway]
            payload = decrypt_pack(envelope["pack"], key)
        except (ValueError, KeyError, TypeError) as err:
            _LOGGER.debug("Ignoring undecodable message on %s: %s", topic, err)
            if kind != "connect" and not retained and self.on_bad_key is not None:
                self.on_bad_key(gateway)
            return

        if kind == "response":
            fut = self._pending.get(str(envelope.get("tcid", "")))
            if fut is not None and not fut.done():
                fut.set_result(payload)
                return
            # Unsolicited reply: attribute it to the unit named in the payload.
            target = str(payload.get("mac") or "").lower()
            handler = self._units.get(target, (None, None))[1]
            if handler is not None:
                handler("response", payload, retained)
            return

        if kind == "connect":
            if self.on_online is not None:
                self.on_online(gateway, payload)
            return

        if kind == "status":
            if len(parts) >= 3:
                child = parts[2].lower()
                handler = self._units.get(child, (None, None))[1]
                if handler is not None:
                    handler("status", payload, retained)
            else:
                self._gateways[gateway]("status", payload, retained)
