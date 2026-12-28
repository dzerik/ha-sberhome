"""Базовый класс HA-сущностей настроек умных колонок Сбера.

Настройки колонок живут в отдельном канале от gateway-устройств: у них нет
`reported_state`, состояние берётся из `coordinator.staros_settings_entities`
(ключ — serial колонки). Общая логика (lookup текущего дескриптора,
device_info привязки к колонке, availability, запись значения) вынесена сюда,
конкретные платформы (switch/select/number) наследуются.
"""

from __future__ import annotations

from typing import Any

from homeassistant.const import Platform
from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from ..adapters.attr_labels import attr_label
from ..adapters.staros import StarosSettingEntity
from ..const import DOMAIN, SPEAKER_MERGE_DOMAIN, STEREO_MERGE_DOMAIN
from ..coordinator import SberHomeConfigEntry, SberHomeCoordinator
from ..runtime.action_errors import async_translate_cloud_errors


def _pair_id(coordinator: SberHomeCoordinator, serial: str) -> str | None:
    """Match the StarOS virtual device to exactly one selected Gateway parent."""
    devices = coordinator.devices
    matches = [
        digest
        for uid, digest in coordinator.stereo_bindings.items()
        if uid in coordinator.entities and uid in devices and devices[uid].serial_number == serial
    ]
    return matches[0] if len(matches) == 1 else None


class SberStarosSettingBase(CoordinatorEntity[SberHomeCoordinator]):
    """Общая база сущности-настройки колонки.

    Значение всегда читается из координатора (не хранится своё), поэтому
    optimistic-обновления и polling автоматически отражаются в UI.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: SberHomeCoordinator,
        spec: StarosSettingEntity,
    ) -> None:
        super().__init__(coordinator)
        self._serial = spec.serial
        self._product = spec.product
        self._node_id = spec.node_id
        self._node_type = spec.node_type
        self._attr_unique_id = spec.unique_id
        self._attr_name = spec.name
        if spec.node_id == "LedBrightness" and spec.name == spec.node_id:
            self._attr_name = attr_label("staros_LedBrightness", coordinator.hass.config.language)
        self._attr_entity_category = spec.entity_category
        self._attr_entity_registry_enabled_default = spec.enabled_by_default
        self._pair_id = None
        if spec.product.lower() == "stereopair":
            self._pair_id = _pair_id(coordinator, spec.serial)
            if self._pair_id:
                self._attr_device_info = DeviceInfo(
                    identifiers={(STEREO_MERGE_DOMAIN, self._pair_id)}
                )
            return
        # Привязка к устройству-колонке (identifiers по serial), чтобы настройки
        # группировались с самим устройством в HA. Плюс общий с sboom_ha
        # identifier — HA сольёт медиа (sboom_ha) и настройки (sberhome) в одну
        # карточку устройства.
        self._attr_device_info = DeviceInfo(
            identifiers={
                (DOMAIN, self._serial),
                (SPEAKER_MERGE_DOMAIN, self._serial),
            }
        )

    def _current(self) -> StarosSettingEntity | None:
        """Актуальный дескриптор из координатора (или None, если исчез)."""
        if self._pair_id and self._pair_id != _pair_id(self.coordinator, self._serial):
            return None
        for ent in self.coordinator.staros_settings_entities.get(self._serial, []):
            if ent.node_id == self._node_id and ent.product == self._product:
                return ent
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Служебные атрибуты набора эквалайзера.

        Фронтенд (панель/карточка sboom) находит сущности эквалайзера по
        `eq_group`/`eq_role` вместо хрупкого матчинга по имени. Для не-эквалайзер
        настроек атрибутов нет.
        """
        spec = self._current()
        if spec is None or spec.eq_group is None:
            return None
        attrs: dict[str, Any] = {"eq_group": spec.eq_group, "eq_role": spec.eq_role}
        if spec.eq_band_index is not None:
            attrs["eq_band_index"] = spec.eq_band_index
        if spec.eq_frequency is not None:
            attrs["eq_frequency"] = spec.eq_frequency
        return attrs

    @property
    def available(self) -> bool:
        return super().available and self._current() is not None

    async def _async_write(self, value: Any) -> None:
        async with async_translate_cloud_errors(self.coordinator):
            if self._node_type == "EQUALIZER" and self._current() is None:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="equalizer_changed"
                )
            try:
                await self.coordinator.async_set_staros_setting(
                    self._serial,
                    self._product,
                    self._node_id,
                    self._node_type,
                    value,
                )
            except ValueError as err:
                if self._node_type != "EQUALIZER":
                    raise
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="equalizer_changed"
                ) from err


@callback
def async_setup_staros_entities(
    entry: SberHomeConfigEntry,
    platform: Platform,
    entity_type: type[SberStarosSettingBase],
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Discover settings when the cloud replaces speakers with a pair or vice versa."""
    coord = entry.runtime_data
    known: set[str] = set()

    @callback
    def discover() -> None:
        added = []
        for specs in coord.staros_settings_entities.values():
            for spec in specs:
                if spec.platform != platform or spec.unique_id in known:
                    continue
                entity = entity_type(coord, spec)
                if entity.device_info is None:
                    continue
                known.add(spec.unique_id)
                added.append(entity)
        if added:
            async_add_entities(added)

    discover()
    entry.async_on_unload(coord.async_add_listener(discover))
