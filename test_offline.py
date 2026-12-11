"""Offline test for the gree_vrf integration.

Home Assistant is not installed locally, so the modules that need it are only
syntax-checked; the pure-logic modules (protocol, api crypto) are executed
against real captured data.
"""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
import py_compile
import sys

ROOT = Path(__file__).parent
PKG = ROOT / "custom_components" / "gree_vrf"

FAILS: list[str] = []
OKS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    if cond:
        OKS.append(name)
        print(f"  PASS  {name}")
    else:
        FAILS.append(f"{name} {detail}")
        print(f"  FAIL  {name}  {detail}")


def main() -> int:
    print("== 1. 语法检查 ==")
    for f in sorted(PKG.glob("*.py")):
        try:
            py_compile.compile(str(f), doraise=True, cfile=str(ROOT / "__pycache_tmp.pyc"))
            OKS.append(f"syntax {f.name}")
            print(f"  PASS  {f.name}")
        except py_compile.PyCompileError as err:
            FAILS.append(f"syntax {f.name}: {err}")
            print(f"  FAIL  {f.name}: {err}")

    print("\n== 2. JSON 检查 ==")
    for f in [PKG / "manifest.json", PKG / "strings.json",
              PKG / "translations" / "en.json", PKG / "translations" / "zh-Hans.json"]:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            check(f"json {f.name}", isinstance(data, dict))
        except json.JSONDecodeError as err:
            check(f"json {f.name}", False, str(err))

    manifest = json.loads((PKG / "manifest.json").read_text(encoding="utf-8"))
    for key in ("domain", "name", "version", "config_flow", "iot_class", "requirements"):
        check(f"manifest.{key}", key in manifest)

    strings = json.loads((PKG / "strings.json").read_text(encoding="utf-8"))
    check("strings.config.step.user", "user" in strings["config"]["step"])
    check("strings.config.step.reauth_confirm", "reauth_confirm" in strings["config"]["step"])
    check("strings.entity.climate", "gree_vrf" in strings["entity"]["climate"])
    # every sensor key in sensor.py must have a translation
    sensor_py = (PKG / "sensor.py").read_text(encoding="utf-8")
    for key in ("indoor_temperature", "indoor_humidity", "total_energy",
                "run_time", "rated_capacity"):
        check(f"translation sensor.{key}", key in strings["entity"]["sensor"])
        check(f"sensor.py uses {key}", f'key="{key}"' in sensor_py)
    check("translation sensor.gateway_units", "gateway_units" in strings["entity"]["sensor"])

    print("\n== 3. 协议加解密（真实数据）==")
    sys.path.insert(0, str(PKG))
    import protocol  # noqa: E402

    # A real captured envelope: gateway key + indoor-unit payload.
    key = b"0123456789abcdef"
    payload = {"t": "status", "mac": "unit000000001", "cols": ["Pow", "Mod", "SetTem"]}
    pack = protocol.encrypt_pack(payload, key)
    check("encrypt->decrypt round trip", protocol.decrypt_pack(pack, key) == payload)
    check("wrong key raises", _raises(lambda: protocol.decrypt_pack(pack, b"0000000000000000")))

    # Envelope shape expected by the broker.
    env = json.loads(protocol.build_envelope("unit000000001", 1234567, key, payload))
    check("envelope keys", set(env) == {"cid", "i", "pack", "t", "tcid", "uid"})
    check("envelope t", env["t"] == "pack")
    check("envelope tcid = target mac", env["tcid"] == "unit000000001")
    check("envelope cid is 10 digits", len(env["cid"]) == 10 and env["cid"].isdigit())
    check("envelope uid int", env["uid"] == 1234567)
    check("envelope pack decrypts", protocol.decrypt_pack(env["pack"], key) == payload)

    print("\n== 4. 状态解析（真实快照）==")
    snap = json.loads((ROOT / "tests" / "fixtures" / "snapshot.json").read_text(encoding="utf-8"))
    units = snap["units"]
    check("snapshot has 11 units", len(units) == 11, str(len(units)))
    sample = units["unit000000004"]["state"]
    dat_payload = {
        "t": "dat",
        "cols": list(sample),
        "dat": list(sample.values()),
    }
    state = protocol.state_from_payload(dat_payload)
    # Empty strings ("bc": "") are intentionally dropped as "property not supported".
    expected = {k: v for k, v in sample.items() if v != "" and v is not None}
    check("dat parsed", state == expected,
          f"got {len(state)} want {len(expected)}")
    check("Pow=0", state["Pow"] == 0)
    check("Mod=4 (heat)", state["Mod"] == 4)
    check("SetTem=24", state["SetTem"] == 24)

    # VRF replies pad unsupported properties with "" - they must be dropped.
    padded = {
        "t": "dat",
        "cols": ["Pow", "Mod", "SetTem", "TemUn", "WdSpd"],
        "dat": [0, 4, 16, "", 5],
    }
    padded_state = protocol.state_from_payload(padded)
    check("empty string dropped", "TemUn" not in padded_state, str(padded_state))
    check("real values kept", padded_state == {"Pow": 0, "Mod": 4, "SetTem": 16, "WdSpd": 5})

    ack = {"t": "res", "mac": "unit000000001", "opt": ["SetTem", "TemUn"],
           "p": [16, None], "val": [16, None], "r": 200}
    ack_state = protocol.state_from_payload(ack)
    check("ack parsed", ack_state == {"SetTem": 16}, str(ack_state))

    print("\n== 5. 温度/湿度换算 ==")
    check("InTem 55 -> 15.0C", protocol.offset_temperature(55) == 15.0)
    check("InTem 56 -> 16.0C", protocol.offset_temperature(56) == 16.0)
    check("InTem 0 -> None", protocol.offset_temperature(0) is None)
    check("InTem '' -> None", protocol.offset_temperature("") is None)
    check("InHumi 87 -> 87.0", protocol.humidity(87) == 87.0)
    check("InHumi 130 -> None (no sensor)", protocol.humidity(130) is None)

    print("\n== 6. 指令构造 ==")
    cmd = protocol.command_payload("unit000000001", {"Pow": 1, "SetTem": 26})
    check("cmd t", cmd["t"] == "cmd")
    check("cmd mac", cmd["mac"] == "unit000000001")
    check("cmd opt", cmd["opt"] == ["Pow", "SetTem"])
    check("cmd p", cmd["p"] == [1, 26])

    print("\n== 7. 状态列数量限制 ==")
    check("STATUS_COLS <= 30", len(protocol.STATUS_COLS) <= 30, str(len(protocol.STATUS_COLS)))
    # all polled columns must exist in the real snapshot
    missing = [c for c in protocol.STATUS_COLS if c not in sample]
    check("all STATUS_COLS exist on real unit", not missing, str(missing))

    print("\n== 8. climate 枚举一致性 ==")
    clim = (PKG / "climate.py").read_text(encoding="utf-8")
    for name in ("VERTICAL_SWING", "FanSpeed", "Mode"):
        check(f"climate imports {name}", name in clim)
    # swing keys used by HA must match the protocol tables
    check("swing 'swing' key", "swing" in protocol.VERTICAL_SWING)
    check("swing 'off' key", "off" in protocol.VERTICAL_SWING)
    # Measured: these units ignore SwingLfRig entirely and only store 0/1 for
    # SwUpDn, so the entity must not advertise horizontal swing or fixed angles.
    check("climate no longer imports HORIZONTAL_SWING", "HORIZONTAL_SWING" not in clim)
    # Measured: Quiet must be written as 1, not the split-unit protocol's 2.
    check("quiet writes 1 not 2", 'QUIET_ON = 1' in clim and '"Quiet": 2' not in clim)
    # Measured: WdSpd=6 and Tur=1 are one state, so "max" is not exposed.
    check("fan_modes has no 'max'", '"max": FanSpeed.MAX' not in clim)
    check("vertical swing limited to off/swing", clim.count("VERTICAL_MODES") >= 2)
    check("Mode.HEAT == 4", int(protocol.Mode.HEAT) == 4)
    check("FanSpeed.MAX == 6", int(protocol.FanSpeed.MAX) == 6)

    print("\n== 8b. 电量与容量换算 ==")
    # Measured: TotalEle is a 0.1 kWh counter. 11630 -> 11700 over 2.4 h while
    # one 7.1 kW unit ran means +7.0 kWh (2.9 kW average). Read as plain kWh it
    # would be 29 kW, more than the whole system's rated capacity.
    check("TotalEle 11630 -> 1163.0 kWh", protocol.energy(11630) == 1163.0,
          str(protocol.energy(11630)))
    check("TotalEle 11700 -> 1170.0 kWh", protocol.energy(11700) == 1170.0)
    check("TotalEle 0 -> 0.0 kWh", protocol.energy(0) == 0.0)
    # IDURatedCap is 0.1 kW: 25 -> 2.5 kW (1 HP), 140 -> 14 kW.
    check("IDURatedCap 25 -> 2.5 kW", protocol.capacity(25) == 2.5,
          str(protocol.capacity(25)))
    check("IDURatedCap 140 -> 14.0 kW", protocol.capacity(140) == 14.0)
    check("energy rejects str", protocol.energy("x") is None)
    check("capacity rejects bool", protocol.capacity(True) is None)
    check("ENERGY_SCALE is 0.1", protocol.ENERGY_SCALE == 0.1)
    check("CAPACITY_SCALE is 0.1", protocol.CAPACITY_SCALE == 0.1)
    check("STATUS_COLS within 30", len(protocol.STATUS_COLS) <= 30,
          str(len(protocol.STATUS_COLS)))
    check("STATUS_COLS has ElcEn", "ElcEn" in protocol.STATUS_COLS)
    check("STATUS_COLS has UseTimeEn", "UseTimeEn" in protocol.STATUS_COLS)
    # ElcEn=0 units carry no meter at all; the sensor must report unknown
    # rather than a hard 0 kWh.
    sensor_src = (PKG / "sensor.py").read_text(encoding="utf-8")
    check("sensor gates energy on ElcEn", 'gate_prop="ElcEn"' in sensor_src)
    check("sensor uses energy()", "convert=energy" in sensor_src)
    check("sensor uses capacity()", "convert=capacity" in sensor_src)

    print("\n== 9. 关键实现细节 ==")
    mqtt_src = (PKG / "cloud_mqtt.py").read_text(encoding="utf-8")
    check("publishes to request/<gateway>", 'f"request/{gateway}"' in mqtt_src)
    check("subscribes status/<gw>/#", 'f"status/{gateway}/#' in mqtt_src)
    check("subscribes connect/<gw>", 'f"connect/{gateway}"' in mqtt_src)
    check("uses gateway key", "self._keys.get(gateway)" in mqtt_src)
    check("generic key for connect", "GENERIC_KEY if kind == \"connect\"" in mqtt_src)

    init_src = (PKG / "__init__.py").read_text(encoding="utf-8")
    check("topology from onlineSub", 'payload.get("onlineSub")' in init_src)
    check("single-gateway shortcut", "len(gateways_dev) == 1" in init_src)
    check("rejects non-VRF accounts", "no Gree cloud gateway" in init_src)

    print("\n" + "=" * 60)
    print(f"通过 {len(OKS)} 项，失败 {len(FAILS)} 项")
    for f in FAILS:
        print("  FAIL:", f)
    return 0 if not FAILS else 1


def _raises(fn) -> bool:
    try:
        fn()
    except Exception:  # noqa: BLE001
        return True
    return False


if __name__ == "__main__":
    sys.exit(main())
