"""Import the HA-dependent modules under a stub `homeassistant` package.

Home Assistant is not installed here, so this only proves that the modules
import cleanly and that the entity classes build with real captured state.
It cannot replace running in HA, but it catches typos, bad imports and
property-logic errors before the package is shipped.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import types

ROOT = Path(__file__).parent
PKG = ROOT / "custom_components" / "gree_vrf"

FAILS: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(f"  {'PASS' if cond else 'FAIL'}  {name}" + (f"  {detail}" if not cond else ""))
    if not cond:
        FAILS.append(name)


# --------------------------------------------------------------------------
# Build a minimal `homeassistant` package tree.
# --------------------------------------------------------------------------
def make_stubs() -> None:
    ha = types.ModuleType("homeassistant")
    ha.__path__ = []
    sys.modules["homeassistant"] = ha

    def mod(name: str, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        sys.modules[name] = m
        parent, _, leaf = name.rpartition(".")
        if parent:
            setattr(sys.modules[parent], leaf, m)
        return m

    class ConfigEntry:
        def __init__(self, data=None, entry_id="test", title="test"):
            self.data = data or {}
            self.entry_id = entry_id
            self.title = title
            self.runtime_data = None

        def async_on_unload(self, _fn):
            return None

        def async_create_background_task(self, _hass, coro, _name):
            return asyncio.ensure_future(coro)

    class _Generic:
        def __class_getitem__(cls, _item):
            return cls

    ConfigEntry.__class_getitem__ = classmethod(lambda cls, item: cls)

    mod("homeassistant.config_entries", ConfigEntry=ConfigEntry,
        ConfigFlow=type("ConfigFlow", (), {}), ConfigFlowResult=dict)

    class _Platform:
        CLIMATE = "climate"
        SENSOR = "sensor"

    mod("homeassistant.const",
        CONF_PASSWORD="password", CONF_USERNAME="username", Platform=_Platform,
        ATTR_TEMPERATURE="temperature", UnitOfTemperature=type("U", (), {"CELSIUS": "°C"}),
        UnitOfEnergy=type("U", (), {"KILO_WATT_HOUR": "kWh"}),
        UnitOfTime=type("U", (), {"HOURS": "h"}),
        EntityCategory=type("E", (), {"DIAGNOSTIC": "diagnostic"}))

    class HomeAssistant:
        loop = None

    mod("homeassistant.core", HomeAssistant=HomeAssistant,
        callback=lambda f: f, ServiceCall=object)

    class HomeAssistantError(Exception):
        pass

    mod("homeassistant.exceptions",
        HomeAssistantError=HomeAssistantError,
        ConfigEntryAuthFailed=type("ConfigEntryAuthFailed", (Exception,), {}),
        ConfigEntryNotReady=type("ConfigEntryNotReady", (Exception,), {}))

    mod("homeassistant.helpers")
    mod("homeassistant.helpers.aiohttp_client",
        async_get_clientsession=lambda _h: None)
    mod("homeassistant.util")
    mod("homeassistant.util.ssl", get_default_context=lambda: None)

    class DeviceInfo(dict):
        def __init__(self, **kw):
            super().__init__(**kw)

    mod("homeassistant.helpers.device_registry",
        CONNECTION_NETWORK_MAC="mac", DeviceInfo=DeviceInfo,
        format_mac=lambda m: ":".join(m[i:i + 2] for i in range(0, 12, 2)).upper())

    class CoordinatorEntity:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(self, coordinator):
            self.coordinator = coordinator

        @property
        def available(self):
            return self.coordinator.last_update_success

    class DataUpdateCoordinator:
        def __class_getitem__(cls, _item):
            return cls

        def __init__(self, hass, logger, config_entry=None, name="", update_interval=None):
            self.hass = hass
            self.logger = logger
            self.config_entry = config_entry
            self.name = name
            self.update_interval = update_interval
            self.data = None
            self.last_update_success = True
            self._listeners = []

        def async_set_updated_data(self, data):
            self.data = data
            self.last_update_success = True

        def async_update_listeners(self):
            pass

        def async_add_listener(self, fn, context=None):
            self._listeners.append(fn)
            return lambda: None

        async def async_request_refresh(self):
            return None

        async def async_refresh(self):
            try:
                self.data = await self._async_update_data()
                self.last_update_success = True
            except Exception:  # noqa: BLE001
                self.last_update_success = False

        async def _async_update_data(self):
            return {}

    mod("homeassistant.helpers.update_coordinator",
        CoordinatorEntity=CoordinatorEntity, DataUpdateCoordinator=DataUpdateCoordinator,
        UpdateFailed=type("UpdateFailed", (Exception,), {}))

    mod("homeassistant.helpers.entity_platform",
        AddConfigEntryEntitiesCallback=object)

    # climate
    class ClimateEntity:
        pass

    class ClimateEntityFeature:
        TARGET_TEMPERATURE = 1
        FAN_MODE = 2
        SWING_MODE = 4
        SWING_HORIZONTAL_MODE = 8
        TURN_ON = 16
        TURN_OFF = 32

    class HVACMode:
        OFF = "off"
        AUTO = "auto"
        COOL = "cool"
        DRY = "dry"
        FAN_ONLY = "fan_only"
        HEAT = "heat"

    class HVACAction:
        OFF = "off"
        IDLE = "idle"
        COOLING = "cooling"
        DRYING = "drying"
        FAN = "fan"
        HEATING = "heating"

    mod("homeassistant.components")
    mod("homeassistant.components.climate",
        ATTR_HVAC_MODE="hvac_mode", ClimateEntity=ClimateEntity,
        ClimateEntityFeature=ClimateEntityFeature, HVACAction=HVACAction,
        HVACMode=HVACMode)

    # sensor
    class SensorEntity:
        pass

    # Real HA's SensorEntityDescription is a frozen dataclass, so the stub must be
    # one too: the integration subclasses it with @dataclass(frozen=True, kw_only=True).
    from dataclasses import dataclass

    @dataclass(frozen=True, kw_only=True)
    class SensorEntityDescription:
        key: str = ""
        translation_key: str | None = None
        device_class: object = None
        state_class: object = None
        native_unit_of_measurement: str | None = None
        entity_category: object = None
        icon: str | None = None
        entity_registry_enabled_default: bool = True

    class SensorDeviceClass:
        TEMPERATURE = "temperature"
        HUMIDITY = "humidity"
        ENERGY = "energy"
        DURATION = "duration"
        FREQUENCY = "frequency"

    class SensorStateClass:
        MEASUREMENT = "measurement"
        TOTAL_INCREASING = "total_increasing"

    mod("homeassistant.components.sensor",
        SensorDeviceClass=SensorDeviceClass, SensorEntity=SensorEntity,
        SensorEntityDescription=SensorEntityDescription,
        SensorStateClass=SensorStateClass)

    # selector / voluptuous used by config_flow
    mod("voluptuous", Schema=lambda *a, **k: object(), Required=lambda *a, **k: object())
    mod("homeassistant.helpers.selector",
        SelectSelector=object, SelectSelectorConfig=object,
        SelectSelectorMode=type("M", (), {"DROPDOWN": "dropdown"}),
        TextSelector=object, TextSelectorConfig=object,
        TextSelectorType=type("T", (), {"EMAIL": "email", "PASSWORD": "password"}))

    # diagnostics
    mod("homeassistant.components.diagnostics",
        async_redact_data=lambda d, _k: d)

    mod("aiohttp", ClientSession=object, ClientTimeout=lambda **k: None,
        ClientError=Exception)


make_stubs()
sys.path.insert(0, str(ROOT / "custom_components"))

print("== 1. 导入全部模块 ==")
import gree_vrf.protocol as protocol  # noqa: E402
import gree_vrf.api as api_mod  # noqa: E402
import gree_vrf.cloud_mqtt as mqtt_mod  # noqa: E402
import gree_vrf.const as const_mod  # noqa: E402
import gree_vrf.coordinator as coord_mod  # noqa: E402
import gree_vrf.entity as entity_mod  # noqa: E402
import gree_vrf.climate as climate_mod  # noqa: E402
import gree_vrf.sensor as sensor_mod  # noqa: E402
import gree_vrf.diagnostics as diag_mod  # noqa: E402
import gree_vrf as pkg  # noqa: E402

for name, m in [("protocol", protocol), ("api", api_mod), ("cloud_mqtt", mqtt_mod),
                ("const", const_mod), ("coordinator", coord_mod), ("entity", entity_mod),
                ("climate", climate_mod), ("sensor", sensor_mod),
                ("diagnostics", diag_mod), ("__init__", pkg)]:
    check(f"import gree_vrf.{name}", m is not None)

check("DOMAIN", const_mod.DOMAIN == "gree_vrf")
check("POLL_INTERVAL set", const_mod.POLL_INTERVAL.total_seconds() > 0)
check("PLATFORMS", set(pkg.PLATFORMS) == {"climate", "sensor"})

print("\n== 2. 实体构建（真实快照）==")
snap = json.loads((ROOT / "tests" / "fixtures" / "snapshot.json").read_text(encoding="utf-8"))


class FakeHass:
    loop = None


def build(device_mac, gateway_mac, name):
    dev = api_mod.CloudDevice(
        mac=device_mac, name=name, key="0123456789abcdef",
        model_id="60a1", firmware="V3.2.M", room="测试", gateway=gateway_mac,
    )
    client = object.__new__(mqtt_mod.GreeMqttClient)
    client._units = {}
    client._gateways = {}
    client._keys = {}
    coordinator = coord_mod.GreeUnitCoordinator(FakeHass(), None, client, dev)
    coordinator.gateway_device_id = "gwdev-" + (info["gateway"] or "")
    coordinator.data = snap["units"][device_mac]["state"]
    return coordinator


for mac, info in list(snap["units"].items())[:3]:
    coordinator = build(mac, info["gateway"], info["name"])
    climate = climate_mod.GreeVrfClimate(coordinator)
    state = coordinator.data
    check(f"{info['name']} hvac_mode",
          climate.hvac_mode == ("off" if not state.get("Pow") else "auto"),
          str(climate.hvac_mode))
    expected_temp = protocol.offset_temperature(state.get("InTem"))
    check(f"{info['name']} current_temperature",
          climate.native_current_temperature == expected_temp,
          f"{climate.native_current_temperature} != {expected_temp}")
    deci = state.get("SetDeciTem")
    check(f"{info['name']} target_temperature",
          climate.native_target_temperature == (deci / 10 if deci else state.get("SetTem")),
          str(climate.native_target_temperature))
    check(f"{info['name']} fan_mode", climate.fan_mode in climate.fan_modes,
          f"{climate.fan_mode} not in {climate.fan_modes}")
    check(f"{info['name']} swing_mode",
          climate.swing_mode in set(climate_mod.VERTICAL_BY_VALUE.values()) | {None},
          str(climate.swing_mode))
    check(f"{info['name']} no horizontal swing feature",
          not (climate._attr_supported_features
               & getattr(climate_mod.ClimateEntityFeature, "SWING_HORIZONTAL_MODE", 8)),
          "SWING_HORIZONTAL_MODE still advertised")
    check(f"{info['name']} swing modes trimmed to off/swing",
          list(climate._attr_swing_modes) == ["off", "swing"],
          str(climate._attr_swing_modes))
    check(f"{info['name']} unique_id", climate._attr_unique_id == f"{mac}_climate")
    check(f"{info['name']} device via gateway",
          climate._attr_device_info["via_device_id"] == "gwdev-" + (info["gateway"] or ""))

    for desc in sensor_mod.SENSORS:
        sensor = sensor_mod.GreeSensor(coordinator, desc)
        val = sensor.native_value
        check(f"{info['name']} sensor {desc.key}", val is None or isinstance(val, (int, float)),
              f"{val!r} ({type(val).__name__})")

print("\n== 3. 状态→实体映射正确性 ==")
st = snap["units"]["unit000000004"]["state"]
check("内机4 室温 55 -> 15C", protocol.offset_temperature(st["InTem"]) == 15.0)
check("内机4 SetDeciTem 240 -> 24C", st["SetDeciTem"] / 10 == 24.0)
check("内机4 InHumi 130 -> None", protocol.humidity(st["InHumi"]) is None)
st2 = snap["units"]["unit000000010"]["state"]
check("内机10 InHumi 87 -> 87%", protocol.humidity(st2["InHumi"]) == 87.0)

print("\n== 3b. 电量实体（实测值）==")
# 内机8 (李广虎空调) carries a meter: ElcEn=1, TotalEle=11640 -> 1164.0 kWh.
st8 = snap["units"]["unit000000008"]["state"]
check("内机8 TotalEle 11640 -> 1164.0 kWh", protocol.energy(st8["TotalEle"]) == 1164.0,
      str(protocol.energy(st8["TotalEle"])))
check("内机8 IDURatedCap 71 -> 7.1 kW", protocol.capacity(st8["IDURatedCap"]) == 7.1,
      str(protocol.capacity(st8["IDURatedCap"])))
# 内机1 has ElcEn=0: no meter at all, so the entity must be unknown, not 0.
st1 = snap["units"]["unit000000001"]["state"]
check("内机1 ElcEn == 0", st1.get("ElcEn") == 0, str(st1.get("ElcEn")))
check("内机1 energy would be 0.0 kWh", protocol.energy(st1["TotalEle"]) == 0.0)
# The shared-counter reality: units 4..11 on one gateway read the same number.
shared = {snap["units"][u]["state"].get("TotalEle")
          for u in ("unit000000004", "unit000000005", "unit000000006",
                    "unit000000007", "unit000000009", "unit000000010",
                    "unit000000011")}
check("同网关 7 台 TotalEle 完全相同（共享计量）", shared == {11630}, str(shared))
check("内机10 SetDeciTem 290 -> 29C", st2["SetDeciTem"] / 10 == 29.0)

print("\n== 4. 网关实体 ==")
gw_dev = api_mod.CloudDevice(
    mac="gw0000000001", name="云控", key="0123456789abcdef",
    model_id="60", firmware="V3.2.M", room="",
)
client = object.__new__(mqtt_mod.GreeMqttClient)
client._units, client._gateways, client._keys = {}, {}, {}
gw_coord = coord_mod.GreeGatewayCoordinator(FakeHass(), None, client, gw_dev)
gw_coord.children = {u for u in snap["units"] if snap["units"][u]["gateway"] == "gw0000000001"}
gw_sensor = sensor_mod.GreeGatewaySensor(gw_coord)
check("gateway children count", gw_sensor.native_value == 8, str(gw_sensor.native_value))
check("gateway unique_id", gw_sensor._attr_unique_id == "gw0000000001_gateway_units")

print("\n== 5. 拓扑判定 ==")
devs = [
    api_mod.CloudDevice("aa0000000001", "gw1", "k" * 16, "60", "V3.2.M", ""),
    api_mod.CloudDevice("bb0000000001", "u1", "k" * 16, "60a1", "V3.2.M", "", "aa0000000001"),
]
check("is_gateway", devs[0].is_gateway and not devs[1].is_gateway)
check("unit gateway link", devs[1].gateway == "aa0000000001")

print("\n== 6. CloudDevice 排序稳定性 ==")
check("13 devices shape", len(snap["gateways"]) == 2 and len(snap["units"]) == 11)

print("\n" + "=" * 60)
print(f"失败 {len(FAILS)} 项")
for f in FAILS:
    print("  FAIL:", f)
sys.exit(0 if not FAILS else 1)
