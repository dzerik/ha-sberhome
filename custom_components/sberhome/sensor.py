"""Support for SberHome sensors — sbermap-driven (PR #3 рефакторинга).

Платформа полностью обслуживается через `coordinator.entities` —
готовый кэш `HaEntityData` из `sbermap`. Никакой ad-hoc логики:
все scaling/units/device_class определены в `sbermap.transform.sber_to_ha`.

Дополнительно добавляется `SberHubSubdeviceCount` для устройств-хабов
(определяются через `coordinator._hub_device_ids()`) — diagnostic sensor
со счётчиком связанных sub-устройств из `/devices/{id}/discovery`.
"""

from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import SberHomeConfigEntry, SberHomeCoordinator
from .entity import SberBaseEntity, supports_sub_pairing
from .sbermap import HaEntityData
from .stereo_entities import async_setup_stereo_entities

PARALLEL_UPDATES = 0
"""Без ограничения: сущности платформы берут данные у координатора и сами в облако не ходят."""


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SberHomeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = []
    for device_id, ha_entities in coordinator.entities.items():
        for ent in ha_entities:
            if ent.platform is Platform.SENSOR and ent.sber_category != "sber_stereo_pair":
                entities.append(SberSbermapSensor(coordinator, device_id, ent))
    # Gateway reports child counts even for devices outside the discovery categories.
    # Только выбранные: счётчик подустройств хаба — такая же сущность, как
    # прочие, и создавать её для невыбранного устройства значит тащить его в
    # Home Assistant мимо выбора пользователя.
    enabled = coordinator.enabled_devices
    hub_ids = dict.fromkeys(coordinator._hub_device_ids())
    for device_id, dto in enabled.items():
        if dto.children and dto.children.limit and supports_sub_pairing(dto):
            hub_ids[device_id] = None
    for device_id in hub_ids:
        if device_id not in enabled:
            continue
        entities.append(SberHubSubdeviceCount(coordinator, device_id))
    async_add_entities(entities)
    from .audio_entities import async_setup_audio_entities

    async_setup_audio_entities(entry, Platform.SENSOR, async_add_entities)
    async_setup_stereo_entities(entry, Platform.SENSOR, async_add_entities)


class SberSbermapSensor(SberBaseEntity, SensorEntity):
    """Universal sensor driven by sbermap HaEntityData."""

    def __init__(
        self,
        coordinator: SberHomeCoordinator,
        device_id: str,
        ha_entity: HaEntityData,
    ) -> None:
        # unique_id-suffix вычисляем как часть после device_id_, иначе "" (primary).
        dto = coordinator.devices.get(device_id)
        device_real_id = (dto.id if dto else None) or device_id
        prefix = f"{device_real_id}_"
        suffix = (
            ha_entity.unique_id[len(prefix) :] if ha_entity.unique_id.startswith(prefix) else ""
        )
        super().__init__(coordinator, device_id, suffix)
        # Запоминаем конкретный unique_id для lookup'а актуальной HaEntityData.
        self._ha_unique_id = ha_entity.unique_id
        self._attr_device_class = ha_entity.device_class
        if ha_entity.options:
            self._attr_options = list(ha_entity.options)
        self._attr_native_unit_of_measurement = ha_entity.unit_of_measurement
        self._attr_state_class = ha_entity.state_class
        if ha_entity.entity_category is not None:
            self._attr_entity_category = ha_entity.entity_category
        if ha_entity.suggested_display_precision is not None:
            self._attr_suggested_display_precision = ha_entity.suggested_display_precision
        if not ha_entity.enabled_by_default:
            self._attr_entity_registry_enabled_default = False
        if ha_entity.icon is not None:
            self._attr_icon = ha_entity.icon

    @property
    def native_value(self) -> float | int | str | None:
        """Каждый раз перечитываем актуальное HaEntityData из coordinator."""
        ent = self._entity_data(self._ha_unique_id)
        if ent is None:
            return None
        return ent.state


class SberHubSubdeviceCount(SberBaseEntity, SensorEntity):
    """Child count reported by Gateway, with discovery as a fallback.

    Источник данных: `coordinator.discovery_info[device_id]` — dict из
    `/devices/{id}/discovery`. Sber возвращает разные shapes для разных
    типов хабов; здесь поддерживается несколько распространённых форм:
    список под ключом `devices`, под `sub_devices`, или просто `count`.
    Если ничего не распарсили — sensor показывает None (unavailable).
    """

    _attr_has_entity_name = True
    # Имя через translation_key (subdevice_count) в translations — иначе
    # _attr_name перебил бы локализацию.
    _attr_icon = "mdi:hubspot"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        coordinator: SberHomeCoordinator,
        device_id: str,
    ) -> None:
        super().__init__(coordinator, device_id, "subdevice_count")

    @property
    def native_value(self) -> int | None:
        dto = self._device_dto
        if dto and dto.children and dto.children.count is not None:
            return int(dto.children.count)
        info = self.coordinator.discovery_info.get(self._device_id)
        if not isinstance(info, dict):
            return None
        for key in ("devices", "sub_devices", "children"):
            value = info.get(key)
            if isinstance(value, list):
                return len(value)
        if isinstance(info.get("count"), int):
            return info["count"]
        return None

    @property
    def extra_state_attributes(self) -> dict[str, int]:
        """Capacity reported by the hub, when present in Gateway."""
        dto = self._device_dto
        if dto and dto.children and dto.children.limit is not None:
            return {"limit": int(dto.children.limit)}
        return {}
