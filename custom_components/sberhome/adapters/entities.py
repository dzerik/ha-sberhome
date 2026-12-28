"""Bind Gateway entity descriptions to the Home Assistant platform enums."""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import TYPE_CHECKING

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.climate import HVACMode
from homeassistant.components.cover import CoverDeviceClass, CoverState
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.components.vacuum import VacuumActivity
from homeassistant.const import EntityCategory, Platform
from salute_mapper.gateway_entities import GatewayEntity
from salute_mapper.gateway_entities import map_device_to_entities as gateway_entities

from .platforms import ha_unit

if TYPE_CHECKING:
    from salute_client.home.dto.device import DeviceDto
    from salute_mapper.records import Pair


@dataclass(frozen=True, slots=True)
class HaEntityData(GatewayEntity[Platform]):
    """Host-specific view of an entity with the original constructor and IDs."""


_CLASSES = {
    Platform.SENSOR: SensorDeviceClass,
    Platform.BINARY_SENSOR: BinarySensorDeviceClass,
    Platform.COVER: CoverDeviceClass,
}
_STATES = {Platform.CLIMATE: HVACMode, Platform.COVER: CoverState, Platform.VACUUM: VacuumActivity}
_FIELDS = tuple(f.name for f in fields(GatewayEntity))


def bind_entity(entity: GatewayEntity) -> HaEntityData:
    """Bind only the HA-specific types, keeping values, order and metadata unchanged."""
    data = {key: getattr(entity, key) for key in _FIELDS}
    platform = Platform(entity.platform)
    data["platform"] = platform
    if entity.device_class and platform in _CLASSES:
        data["device_class"] = _CLASSES[platform](entity.device_class)
    if entity.state is not None and platform in _STATES:
        data["state"] = _STATES[platform](entity.state)
    if entity.entity_category:
        data["entity_category"] = EntityCategory(entity.entity_category)
    if entity.state_class:
        data["state_class"] = SensorStateClass(entity.state_class)
    data["unit_of_measurement"] = ha_unit(entity.unit_of_measurement)
    return HaEntityData(**data)


def map_device_to_entities(dto: DeviceDto, *, pair: Pair | None = None) -> list[HaEntityData]:
    """Bind the complete Gateway projection to typed HA descriptors."""
    return [bind_entity(item) for item in gateway_entities(dto, pair=pair)]
