"""Home Assistant units and typed climate state."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant import const
from homeassistant.components.climate import HVACMode
from homeassistant.const import (
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfPower,
    UnitOfPressure,
    UnitOfTemperature,
    UnitOfTime,
)

if TYPE_CHECKING:
    from salute_client.home.dto.device import DeviceDto
    from salute_mapper.gateway_climate import ClimateConfig


_UNITS: dict[str, str] = {
    member.value: member
    for member in (
        UnitOfElectricCurrent.AMPERE,
        UnitOfElectricPotential.VOLT,
        UnitOfPower.WATT,
        UnitOfPressure.HPA,
        UnitOfTemperature.CELSIUS,
        UnitOfTime.MINUTES,
    )
}

# Older HA versions use the same unit strings supplied by the mapper.
_density = getattr(const, "UnitOfDensity", None)
_ratio = getattr(const, "UnitOfRatio", None)
if _density is not None and _ratio is not None:
    _UNITS.update(
        {
            unit.value: unit
            for unit in (
                _density.MICROGRAMS_PER_CUBIC_METER,
                _density.MILLIGRAMS_PER_CUBIC_METER,
                _ratio.PARTS_PER_MILLION,
            )
        }
    )


def ha_unit(unit: str | None) -> str | None:
    """Keep unknown units verbatim and use HA enums where available."""
    return _UNITS.get(unit, unit) if unit is not None else None


@dataclass(slots=True, frozen=True)
class ClimateState:
    """Snapshot of HVAC state from DeviceDto."""

    is_on: bool
    hvac_mode: HVACMode
    target_temperature: float | None = None
    current_temperature: float | None = None
    fan_mode: str | None = None


def climate_state_from_dto(dto: DeviceDto, config: ClimateConfig) -> ClimateState:
    """Project the Gateway profile into the climate state used by Home Assistant."""
    readings = config.read_device(dto)
    target = readings.get("target_temperature")
    current = readings.get("current_temperature")
    fan = readings.get("fan_mode")
    return ClimateState(
        is_on=readings["on_off"],
        hvac_mode=HVACMode(readings["hvac_mode"]),
        target_temperature=float(target) if target is not None else None,
        current_temperature=float(current) if current is not None else None,
        fan_mode=str(fan) if fan is not None else None,
    )


# ============================================================================
# Command builders
# ============================================================================
