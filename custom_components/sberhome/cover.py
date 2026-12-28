"""Support for SberHome covers."""

from __future__ import annotations

from typing import Any

from homeassistant.components.cover import (
    ATTR_POSITION,
    CoverEntity,
    CoverEntityFeature,
    CoverState,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from salute_mapper.gateway_registry import cover_config_for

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
    entities: list[SberSbermapCover] = []
    for device_id, ha_entities in coordinator.entities.items():
        for ent in ha_entities:
            if ent.platform is Platform.COVER:
                entities.append(SberSbermapCover(coordinator, device_id, ent))
    async_add_entities(entities)


class SberSbermapCover(SberBaseEntity, CoverEntity):
    """Universal cover — read через coordinator.entities, write через bundle."""

    def __init__(
        self,
        coordinator: SberHomeCoordinator,
        device_id: str,
        ha_entity: HaEntityData,
    ) -> None:
        super().__init__(coordinator, device_id)
        self._ha_unique_id = ha_entity.unique_id
        if ha_entity.device_class is not None:
            self._attr_device_class = ha_entity.device_class
        self._cover_category = ha_entity.sber_category or ""
        config = cover_config_for(self._cover_category)
        features = CoverEntityFeature.OPEN | CoverEntityFeature.CLOSE
        if config.supports_set_position:
            features |= CoverEntityFeature.SET_POSITION
        if config.supports_stop:
            features |= CoverEntityFeature.STOP
        self._attr_supported_features = features

    def _ent(self) -> HaEntityData | None:
        return self._entity_data(self._ha_unique_id)

    @property
    def current_cover_position(self) -> int | None:
        ent = self._ent()
        if ent is None:
            return None
        return ent.attributes.get("current_position")

    @property
    def is_closed(self) -> bool | None:
        ent = self._ent()
        if ent is None:
            return None
        if ent.state == CoverState.CLOSED:
            return True
        if ent.state in (CoverState.OPEN, CoverState.OPENING, CoverState.CLOSING):
            return False
        return None

    @property
    def is_opening(self) -> bool | None:
        ent = self._ent()
        return ent is not None and ent.state == CoverState.OPENING

    @property
    def is_closing(self) -> bool | None:
        ent = self._ent()
        return ent is not None and ent.state == CoverState.CLOSING

    async def _send_cover_command(self, key: str, value: str | int) -> None:
        """Reject commands outside this Gateway device's profile before sending."""
        try:
            attrs = commands.cover_command(category=self._cover_category, key=key, value=value)
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc
        await self._async_send_attrs(attrs)

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self._send_cover_command("open_set", "open")

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self._send_cover_command("open_set", "close")

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        await self._send_cover_command("open_percentage", kwargs[ATTR_POSITION])

    async def async_stop_cover(self, **kwargs: Any) -> None:
        await self._send_cover_command("open_set", "stop")
