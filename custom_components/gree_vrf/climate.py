"""Climate entity for Gree+ VRF indoor units."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import GreeVrfConfigEntry
from .entity import GreeUnitEntity
from .protocol import (
    MAX_TEMP,
    MIN_TEMP,
    VERTICAL_SWING,
    FanSpeed,
    Mode,
    offset_temperature,
)

PARALLEL_UPDATES = 1

HVAC_MODES = {
    Mode.AUTO: HVACMode.AUTO,
    Mode.COOL: HVACMode.COOL,
    Mode.DRY: HVACMode.DRY,
    Mode.FAN: HVACMode.FAN_ONLY,
    Mode.HEAT: HVACMode.HEAT,
}
GREE_MODES = {hvac: mode for mode, hvac in HVAC_MODES.items()}

FAN_SPEEDS = {
    "auto": FanSpeed.AUTO,
    "low": FanSpeed.LOW,
    "medium_low": FanSpeed.MEDIUM_LOW,
    "medium": FanSpeed.MEDIUM,
    "medium_high": FanSpeed.MEDIUM_HIGH,
    "high": FanSpeed.HIGH,
}
# Measured on 605e/6000 indoor units: WdSpd=6 and Tur=1 are the *same* state.
# Writing WdSpd=6 makes the unit report Tur=1, and writing Tur=1 forces
# WdSpd=6. So "max" is not a separate speed; it is turbo, exposed once.
FAN_QUIET = "quiet"
FAN_TURBO = "turbo"

# Measured: the unit only stores Quiet=1. Writing the value 2 that the Gree+
# split-unit protocol uses is silently ignored, which made "quiet" a no-op.
QUIET_ON = 1

VERTICAL_BY_VALUE = {v: k for k, v in VERTICAL_SWING.items()}

# Measured on MC31-00/F gateways with 605e/6000 indoor units: the gateway
# acknowledges every value with r=200, but the unit only *stores* 0 (off) and
# 1 (full swing) for SwUpDn, and ignores SwingLfRig entirely (the indoor units
# in this system have no left/right louver motor). Offering the unsupported
# options would silently do nothing, so only expose what really works.
VERTICAL_MODES = ["off", "swing"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: GreeVrfConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add a climate entity per indoor unit."""
    async_add_entities(GreeVrfClimate(c) for c in entry.runtime_data.units.values())


class GreeVrfClimate(GreeUnitEntity, ClimateEntity):
    """A Gree VRF indoor unit."""

    _attr_name = None
    _attr_translation_key = "gree_vrf"
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 1
    _attr_min_temp = MIN_TEMP
    _attr_max_temp = MAX_TEMP
    _attr_hvac_modes = [HVACMode.OFF, *HVAC_MODES.values()]
    _attr_swing_modes = VERTICAL_MODES
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.SWING_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(self, coordinator) -> None:
        super().__init__(coordinator, "climate")

    @property
    def _state(self) -> dict[str, Any]:
        return self.coordinator.data or {}

    @property
    def hvac_mode(self) -> HVACMode | None:
        if not self._state.get("Pow"):
            return HVACMode.OFF
        return HVAC_MODES.get(self._state.get("Mod"))

    @property
    def hvac_action(self) -> HVACAction | None:
        state = self._state
        if not state.get("Pow"):
            return HVACAction.OFF
        mode = state.get("Mod")
        if mode == Mode.FAN:
            return HVACAction.FAN
        if mode == Mode.DRY:
            return HVACAction.DRYING
        if mode == Mode.COOL:
            return HVACAction.COOLING
        if mode == Mode.HEAT:
            return HVACAction.HEATING
        # Auto: fall back to the room temperature against the set point.
        room, target = offset_temperature(state.get("InTem")), state.get("SetTem")
        if room is None or not isinstance(target, (int, float)):
            return None
        return HVACAction.COOLING if room > target else HVACAction.HEATING

    @property
    def native_current_temperature(self) -> float | None:
        return offset_temperature(self._state.get("InTem"))

    @property
    def native_target_temperature(self) -> float | None:
        deci = self._state.get("SetDeciTem")
        if isinstance(deci, (int, float)) and deci > 0:
            return deci / 10
        tem = self._state.get("SetTem")
        return tem if isinstance(tem, (int, float)) else None

    @property
    def fan_modes(self) -> list[str]:
        """Turbo is only offered in Cool and Heat, as in the Gree+ app."""
        if self._state.get("Mod") in (Mode.COOL, Mode.HEAT):
            return [*FAN_SPEEDS, FAN_QUIET, FAN_TURBO]
        return [*FAN_SPEEDS, FAN_QUIET]

    @property
    def fan_mode(self) -> str | None:
        state = self._state
        if state.get("Tur"):
            return FAN_TURBO
        if state.get("Quiet"):
            return FAN_QUIET
        speed = state.get("WdSpd")
        return next((name for name, value in FAN_SPEEDS.items() if value == speed), None)
    @property
    def swing_mode(self) -> str | None:
        return VERTICAL_BY_VALUE.get(self._state.get("SwUpDn"))

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        if hvac_mode == HVACMode.OFF:
            await self.coordinator.async_send({"Pow": 0})
        else:
            await self.coordinator.async_send(
                {"Mod": int(GREE_MODES[hvac_mode]), "Pow": 1}
            )

    async def async_turn_on(self) -> None:
        await self.coordinator.async_send({"Pow": 1})

    async def async_turn_off(self) -> None:
        await self.coordinator.async_send({"Pow": 0})

    async def async_set_temperature(self, **kwargs: Any) -> None:
        values: dict[str, int] = {}
        if (hvac_mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            if hvac_mode == HVACMode.OFF:
                values["Pow"] = 0
            else:
                values.update({"Mod": int(GREE_MODES[hvac_mode]), "Pow": 1})
        if (temperature := kwargs.get(ATTR_TEMPERATURE)) is not None:
            # SetTem is whole degrees; SetDeciTem is the same value x10.
            values.update({"SetTem": round(temperature), "SetDeciTem": round(temperature * 10)})
        if values:
            await self.coordinator.async_send(values)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        if fan_mode == FAN_TURBO:
            # Turbo forces WdSpd=6 on the unit; send both so the state matches.
            await self.coordinator.async_send(
                {"Tur": 1, "Quiet": 0, "WdSpd": int(FanSpeed.MAX)}
            )
        elif fan_mode == FAN_QUIET:
            # Order matters: the unit applies options left to right, and a
            # trailing Tur=0 cancels the Quiet that precedes it. Measured:
            # {Quiet:1} ok, {Tur:0,Quiet:1} ok, {Quiet:1,Tur:0} ignored.
            await self.coordinator.async_send({"Tur": 0, "Quiet": QUIET_ON})
        else:
            # Leaving quiet/turbo needs an explicit 0 for both, otherwise the
            # unit keeps the previous flag and stays in that mode.
            await self.coordinator.async_send(
                {"WdSpd": int(FAN_SPEEDS[fan_mode]), "Tur": 0, "Quiet": 0}
            )

    async def async_set_swing_mode(self, swing_mode: str) -> None:
        await self.coordinator.async_send({"SwUpDn": VERTICAL_SWING[swing_mode]})
