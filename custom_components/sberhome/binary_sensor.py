"""Support for SberHome binary sensors.

Платформа полностью обслуживается через `coordinator.entities`.
"""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .adapters.entities import HaEntityData
from .audio.stereo_entities import async_setup_stereo_entities
from .const import DOMAIN
from .coordinator import SberHomeConfigEntry, SberHomeCoordinator
from .entity import SberBaseEntity, supports_sub_pairing

PARALLEL_UPDATES = 0
"""Без ограничения: сущности платформы берут данные у координатора и сами в облако не ходят."""


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SberHomeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[BinarySensorEntity] = []
    mapped_pairing: set[str] = set()
    for device_id, ha_entities in coordinator.entities.items():
        for ent in ha_entities:
            if ent.platform is Platform.BINARY_SENSOR and ent.sber_category != "sber_stereo_pair":
                entities.append(SberSbermapBinarySensor(coordinator, device_id, ent))
                if ent.state_attribute_key == "sub_pairing":
                    mapped_pairing.add(device_id)
    for device_id, dto in coordinator.enabled_devices.items():
        if device_id not in mapped_pairing and supports_sub_pairing(dto):
            entities.append(SberHubPairing(coordinator, device_id))
    # Sber-wide "at_home" — глобальная переменная, читаемая через
    # /scenario/v2/home/variable/at_home. Прикрепляется к virtual
    # device-group "Sber Scenarios" (тот же что для scenario buttons).
    for home in coordinator.homes:
        entities.append(SberAtHomeBinarySensor(coordinator, home["id"], home["name"]))
    async_add_entities(entities)
    async_setup_stereo_entities(entry, Platform.BINARY_SENSOR, async_add_entities)


class SberHubPairing(SberBaseEntity, BinarySensorEntity):
    """Report Gateway pairing without requesting or initiating discovery."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:access-point-plus"

    def __init__(self, coordinator: SberHomeCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id, "sub_pairing")

    @property
    def is_on(self) -> bool | None:
        dto = self._device_dto
        state = dto.reported("sub_pairing") if dto else None
        return state.bool_value if state and state.type == "BOOL" else None


class SberSbermapBinarySensor(SberBaseEntity, BinarySensorEntity):
    """Universal binary sensor driven by HaEntityData."""

    def __init__(
        self,
        coordinator: SberHomeCoordinator,
        device_id: str,
        ha_entity: HaEntityData,
    ) -> None:
        dto = coordinator.devices.get(device_id)
        device_real_id = (dto.id if dto else None) or device_id
        prefix = f"{device_real_id}_"
        suffix = (
            ha_entity.unique_id[len(prefix) :] if ha_entity.unique_id.startswith(prefix) else ""
        )
        super().__init__(coordinator, device_id, suffix)
        self._ha_unique_id = ha_entity.unique_id
        # Keep existing automations working when a speaker also exposes a writable switch.
        if (
            ha_entity.state_attribute_key == "staros_assistant_sounds_enabled"
            and dto is not None
            and dto.serial_number
            and any(
                setting.node_id == "assistant_sounds_enabled"
                and setting.platform == Platform.SWITCH
                for setting in coordinator.staros_settings_entities.get(dto.serial_number, ())
            )
        ):
            self._attr_entity_registry_visible_default = False
        self._attr_device_class = ha_entity.device_class
        if ha_entity.entity_category is not None:
            self._attr_entity_category = ha_entity.entity_category
        if not ha_entity.enabled_by_default:
            self._attr_entity_registry_enabled_default = False
        if ha_entity.icon is not None:
            self._attr_icon = ha_entity.icon

    @property
    def is_on(self) -> bool | None:
        ent = self._entity_data(self._ha_unique_id)
        if ent is None:
            return None
        # state хранится как "on"/"off"/None из STATE_ON/STATE_OFF.
        if ent.state == "on":
            return True
        if ent.state == "off":
            return False
        return None


class SberAtHomeBinarySensor(CoordinatorEntity[SberHomeCoordinator], BinarySensorEntity):
    """Read-only mirror Sber-переменной at_home (присутствие в доме).

    Запись доступна через `switch.sber_at_home` (см. switch.py) — он
    шлёт `set_at_home` через ScenarioAPI. Sensor нужен для использования
    в HA-автоматизациях как trigger / condition с понятной семантикой
    `binary_sensor` device_class=presence.
    """

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PRESENCE
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:home-account"

    def __init__(self, coordinator: SberHomeCoordinator, home_id: str, home_name: str) -> None:
        super().__init__(coordinator)
        self._home_id = home_id
        self._attr_name = f"At home ({home_name})"
        self._attr_unique_id = f"sberhome_at_home_sensor_{home_id}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, "scenarios")},
            "name": "Sber Scenarios",
            "manufacturer": "Sberdevices",
            "model": "Cloud Scenarios",
            "entry_type": "service",
        }

    @property
    def available(self) -> bool:
        return super().available and self._home_id in self.coordinator.at_home

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.at_home.get(self._home_id)
