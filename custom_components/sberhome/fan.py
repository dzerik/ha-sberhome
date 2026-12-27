"""Support for SberHome fans."""

from __future__ import annotations

from typing import Any

from homeassistant.components.fan import FanEntity, FanEntityFeature
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .adapters.commands import commands
from .adapters.entities import HaEntityData
from .coordinator import SberHomeConfigEntry, SberHomeCoordinator
from .entity import SberBaseEntity

PARALLEL_UPDATES = 1
"""Команды сущностей платформы уходят в облако Сбера по одной.

Облако одно на весь аккаунт и на всплеск запросов отвечает 429; опрос состояния
идёт через координатор и этим ограничением не задерживается.
"""


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SberHomeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    entities: list[SberSbermapFan] = []
    for device_id, ha_entities in coordinator.entities.items():
        for ent in ha_entities:
            if ent.platform is Platform.FAN:
                entities.append(SberSbermapFan(coordinator, device_id, ent))
    async_add_entities(entities)


class SberSbermapFan(SberBaseEntity, FanEntity):
    """Universal fan — preset_mode mapped from HaEntityData.options."""

    _enable_turn_on_off_backwards_compatibility = False

    def __init__(
        self,
        coordinator: SberHomeCoordinator,
        device_id: str,
        ha_entity: HaEntityData,
    ) -> None:
        super().__init__(coordinator, device_id)
        self._ha_unique_id = ha_entity.unique_id
        self._sber_category = ha_entity.sber_category
        features = FanEntityFeature.TURN_ON | FanEntityFeature.TURN_OFF
        if ha_entity.options:
            features |= FanEntityFeature.PRESET_MODE
            self._attr_preset_modes = list(ha_entity.options)
        self._attr_supported_features = features

    def _ent(self) -> HaEntityData | None:
        return self._entity_data(self._ha_unique_id)

    @property
    def is_on(self) -> bool | None:
        ent = self._ent()
        if ent is None:
            return None
        return ent.state == "on"

    @property
    def preset_mode(self) -> str | None:
        ent = self._ent()
        if ent is None:
            return None
        return ent.attributes.get("preset_mode")

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        await self._async_send_attrs(
            commands.fan_preset(
                device_id=self._device_id, preset_mode=preset_mode, category=self._sber_category
            )
        )

    async def async_turn_on(
        self,
        percentage: int | None = None,
        preset_mode: str | None = None,
        **kwargs: Any,
    ) -> None:
        await self._async_send_attrs(
            commands.fan_turn_on(
                device_id=self._device_id, preset_mode=preset_mode, category=self._sber_category
            )
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_send_attrs(commands.fan_turn_off(device_id=self._device_id))
