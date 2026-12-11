"""Gree+ VRF wire protocol.

Unlike Gree's older WiFi modules (UDP 7000) and unlike Gree+ split units, a
**VRF / multi-split system** has two levels:

    cloud broker  <--MQTT/TLS:1984-->  gateway ("云控", mid=60)  <--CAN-->  indoor units

The app therefore never talks to an indoor unit directly. It publishes to
``request/<gateway_mac>`` and puts the *indoor unit* mac inside the payload.
Replies come back on ``response/<gateway_mac>`` and full snapshots are kept
retained on ``status/<gateway_mac>/<indoor_unit_mac>``.

Every payload is a JSON envelope whose ``pack`` field is
AES-128-ECB(PKCS#7) encrypted JSON. For VRF traffic the key is the
**gateway's** key (the indoor unit's own key does not decrypt these).
``connect/<gateway_mac>`` notices use Gree's generic key.

This module has no Home Assistant dependencies so it can be tested on its own.
"""

from __future__ import annotations

import base64
import json
import random
from enum import IntEnum
from typing import Any

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

GENERIC_KEY = b"a3K8Bx%2r8Y7#xDh"

# VRF indoor units report InTem with a +40 offset, like TemSen on split units.
TEMP_OFFSET = 40
# Humidity readings above this are "sensor not fitted" markers (observed: 130).
HUMIDITY_INVALID = 101

# TotalEle is a counter in 0.1 kWh steps, not kWh. Measured across two readings
# 2.4 h apart: 11630 -> 11700, i.e. +70 = 7.0 kWh. With one 7.1 kW indoor unit
# running that is 2.9 kW average, which fits. Read as plain kWh it would be
# 29 kW, more than the whole system's rated capacity.
ENERGY_SCALE = 0.1

# IDURatedCap is likewise in 0.1 kW (25 -> 2.5 kW / 1 HP, 140 -> 14 kW).
CAPACITY_SCALE = 0.1

MIN_TEMP = 16
MAX_TEMP = 30

# A status query with more than ~30 column names is silently dropped by the
# gateway, so the poll set is kept small.
STATUS_COLS = [
    "Pow",
    "Mod",
    "SetTem",
    "SetDeciTem",
    "WdSpd",
    "Quiet",
    "Tur",
    "SwUpDn",
    "SwingLfRig",
    "InTem",
    "InHumi",
    "InHumiEn",
    "AllErr",
    "ErrType1",
    "ErrType2",
    "SysSta",
    "IDURunMod",
    "TotalEle",
    "ElcEn",
    "UseTime",
    "UseTimeEn",
    "IDURatedCap",
    "SwhSlp",
]

GATEWAY_INFO_COLS = ["name", "ver", "hid", "host"]


class Mode(IntEnum):
    """Values of the ``Mod`` property."""

    AUTO = 0
    COOL = 1
    DRY = 2
    FAN = 3
    HEAT = 4


class FanSpeed(IntEnum):
    """Values of the ``WdSpd`` property (0 = auto, 1..6 ascending)."""

    AUTO = 0
    LOW = 1
    MEDIUM_LOW = 2
    MEDIUM = 3
    MEDIUM_HIGH = 4
    HIGH = 5
    MAX = 6


VERTICAL_SWING = {
    "off": 0,
    "swing": 1,
    "fixed_top": 2,
    "fixed_upper": 3,
    "fixed_middle": 4,
    "fixed_lower": 5,
    "fixed_bottom": 6,
}

HORIZONTAL_SWING = {
    "off": 0,
    "swing": 1,
    "fixed_left": 2,
    "fixed_left_center": 3,
    "fixed_center": 4,
    "fixed_right_center": 5,
    "fixed_right": 6,
}


def encrypt_pack(payload: dict[str, Any], key: bytes) -> str:
    """Encrypt a JSON payload into a base64 ``pack`` string."""
    data = json.dumps(payload, separators=(",", ":")).encode()
    pad = 16 - len(data) % 16
    encryptor = Cipher(algorithms.AES(key), modes.ECB()).encryptor()  # noqa: S305
    return base64.b64encode(
        encryptor.update(data + bytes([pad]) * pad) + encryptor.finalize()
    ).decode()


def decrypt_pack(pack: str, key: bytes) -> dict[str, Any]:
    """Decrypt a base64 ``pack`` string into its JSON payload."""
    raw = base64.b64decode(pack)
    if not raw or len(raw) % 16:
        raise ValueError("pack is not a whole number of AES blocks")
    decryptor = Cipher(algorithms.AES(key), modes.ECB()).decryptor()  # noqa: S305
    plain = decryptor.update(raw) + decryptor.finalize()
    pad = plain[-1]
    if not 1 <= pad <= 16 or plain[-pad:] != bytes([pad]) * pad:
        raise ValueError("bad padding (wrong key?)")
    try:
        return json.loads(plain[:-pad])
    except (UnicodeDecodeError, json.JSONDecodeError) as err:
        raise ValueError("pack did not decrypt to JSON") from err


def new_cid() -> str:
    """Return a random request id."""
    return str(random.randint(1_000_000_000, 9_999_999_999))  # noqa: S311


def build_envelope(mac: str, uid: int, key: bytes, payload: dict[str, Any]) -> str:
    """Build the envelope published to ``request/<gateway_mac>``."""
    return json.dumps(
        {
            "cid": new_cid(),
            "i": 0,
            "pack": encrypt_pack(payload, key),
            "t": "pack",
            "tcid": mac,
            "uid": uid,
        },
        separators=(",", ":"),
    )


def status_payload(mac: str, cols: list[str] | None = None) -> dict[str, Any]:
    """Payload asking ``mac`` for the current value of ``cols``."""
    return {"t": "status", "mac": mac, "cols": list(cols or STATUS_COLS)}


def command_payload(mac: str, values: dict[str, int]) -> dict[str, Any]:
    """Payload setting one or more properties on ``mac``."""
    return {"t": "cmd", "mac": mac, "opt": list(values), "p": list(values.values())}


def state_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Extract ``{property: value}`` from a ``dat`` (status) or ``res`` (ack) payload."""
    kind = payload.get("t")
    if kind == "dat":
        cols, values = payload.get("cols") or [], payload.get("dat") or []
    elif kind == "res":
        cols = payload.get("opt") or []
        values = payload.get("val") or payload.get("p") or []
    else:
        return {}
    if len(cols) != len(values):
        return {}
    # VRF replies pad unsupported properties with "" / null; keep only real values.
    return {
        col: val
        for col, val in zip(cols, values, strict=True)
        if val is not None and val != ""
    }


def offset_temperature(value: Any) -> float | None:
    """Convert a +40-offset temperature reading to degrees Celsius."""
    if not isinstance(value, (int, float)) or value <= 0:
        return None
    return value - TEMP_OFFSET


def scaled(value: Any, factor: float) -> float | None:
    """Apply a scale factor to a raw counter reading."""
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    return round(value * factor, 1)


def energy(value: Any) -> float | None:
    """Convert a ``TotalEle`` counter (0.1 kWh) to kWh."""
    return scaled(value, ENERGY_SCALE)


def capacity(value: Any) -> float | None:
    """Convert ``IDURatedCap`` (0.1 kW) to kW."""
    return scaled(value, CAPACITY_SCALE)


def humidity(value: Any) -> float | None:
    """Convert an ``InHumi`` reading, rejecting the "not fitted" marker."""
    if not isinstance(value, (int, float)) or value < 0 or value >= HUMIDITY_INVALID:
        return None
    return float(value)
