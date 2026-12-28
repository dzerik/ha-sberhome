"""Support for SberHome TVs."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.components.media_player import (
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_platform
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from salute_mapper.media import TV_SOURCES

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
    entities: list[SberSbermapMediaPlayer] = []
    for device_id, ha_entities in coordinator.entities.items():
        for ent in ha_entities:
            if ent.platform is Platform.MEDIA_PLAYER:
                entities.append(SberSbermapMediaPlayer(coordinator, device_id, ent))
    async_add_entities(entities)
    from .audio.entities import async_setup_audio_entities

    async_setup_audio_entities(entry, Platform.MEDIA_PLAYER, async_add_entities)

    try:
        platform = entity_platform.async_get_current_platform()
    except RuntimeError:
        return
    platform.async_register_entity_service(
        "send_custom_key",
        {vol.Required("key"): vol.In(["confirm", "back", "home"])},
        "async_send_custom_key",
        required_features=[MediaPlayerEntityFeature.SELECT_SOURCE],
    )
    platform.async_register_entity_service(
        "send_direction",
        {vol.Required("direction"): vol.In(["up", "down", "left", "right"])},
        "async_send_direction",
        required_features=[MediaPlayerEntityFeature.SELECT_SOURCE],
    )
    platform.async_register_entity_service(
        "play_channel",
        {vol.Required("channel"): vol.Coerce(int)},
        "async_play_channel",
        required_features=[MediaPlayerEntityFeature.SELECT_SOURCE],
    )


class SberSbermapMediaPlayer(SberBaseEntity, MediaPlayerEntity):
    _attr_supported_features = (
        MediaPlayerEntityFeature.TURN_ON
        | MediaPlayerEntityFeature.TURN_OFF
        | MediaPlayerEntityFeature.VOLUME_SET
        | MediaPlayerEntityFeature.VOLUME_STEP
        | MediaPlayerEntityFeature.VOLUME_MUTE
        | MediaPlayerEntityFeature.SELECT_SOURCE
    )

    def __init__(
        self,
        coordinator: SberHomeCoordinator,
        device_id: str,
        ha_entity: HaEntityData,
    ) -> None:
        super().__init__(coordinator, device_id)
        self._ha_unique_id = ha_entity.unique_id
        self._attr_source_list = list(TV_SOURCES)

    def _ent(self) -> HaEntityData | None:
        return self._entity_data(self._ha_unique_id)

    @property
    def state(self) -> MediaPlayerState | None:
        """Unknown power stays unknown; connectivity is handled by available."""
        ent = self._ent()
        if ent is None or ent.state not in ("on", "off"):
            return None
        return MediaPlayerState.ON if ent.state == "on" else MediaPlayerState.OFF

    @property
    def assumed_state(self) -> bool:
        """Keep both native power controls visible without a confirmed state."""
        ent = self._ent()
        return ent is not None and bool(ent.attributes.get("assumed_state"))

    @property
    def volume_level(self) -> float | None:
        ent = self._ent()
        if ent is None:
            return None
        return ent.attributes.get("volume_level")

    @property
    def is_volume_muted(self) -> bool | None:
        ent = self._ent()
        if ent is None:
            return None
        return ent.attributes.get("is_volume_muted")

    @property
    def source(self) -> str | None:
        ent = self._ent()
        if ent is None:
            return None
        return ent.attributes.get("source")

    async def async_turn_on(self) -> None:
        await self._async_send_attrs(commands.power(device_id=self._device_id, is_on=True))

    async def async_turn_off(self) -> None:
        await self._async_send_attrs(commands.power(device_id=self._device_id, is_on=False))

    async def async_set_volume_level(self, volume: float) -> None:
        await self._async_send_attrs(
            commands.tv_volume(device_id=self._device_id, volume_level=volume)
        )

    async def async_volume_up(self) -> None:
        await self._async_send_attrs(
            commands.tv_volume_step(device_id=self._device_id, direction="+")
        )

    async def async_volume_down(self) -> None:
        await self._async_send_attrs(
            commands.tv_volume_step(device_id=self._device_id, direction="-")
        )

    async def async_mute_volume(self, mute: bool) -> None:
        await self._async_send_attrs(commands.tv_mute(device_id=self._device_id, mute=mute))

    async def async_select_source(self, source: str) -> None:
        await self._async_send_attrs(commands.tv_source(device_id=self._device_id, source=source))

    async def async_send_custom_key(self, key: str) -> None:
        await self._async_send_attrs(commands.tv_custom_key(device_id=self._device_id, key=key))

    async def async_send_direction(self, direction: str) -> None:
        await self._async_send_attrs(
            commands.tv_direction(device_id=self._device_id, direction=direction)
        )

    async def async_play_channel(self, channel: int) -> None:
        await self._async_send_attrs(
            commands.tv_channel(device_id=self._device_id, channel=channel)
        )
