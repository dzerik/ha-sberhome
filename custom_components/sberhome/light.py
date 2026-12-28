"""Bind shared Gateway lamp and indicator profiles to Home Assistant."""

from __future__ import annotations

from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ATTR_EFFECT,
    ATTR_HS_COLOR,
    ATTR_WHITE,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from salute_client.home.dto import IndicatorColor
from salute_mapper.gateway_entities import resolve_device_category
from salute_mapper.gateway_light import (
    Indicator,
    LightConfig,
    light_config_from_device,
    light_state_from_device,
)

from .adapters.commands import build_light_command
from .const import DOMAIN, LOGGER
from .coordinator import SberHomeConfigEntry, SberHomeCoordinator
from .entity import SberBaseEntity
from .runtime.action_errors import async_translate_cloud_errors

_LIGHT_CATEGORIES = {"light", "led_strip"}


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
    entities: list[LightEntity] = []
    for device_id, dto in coordinator.enabled_devices.items():
        category = resolve_device_category(dto)
        if category not in _LIGHT_CATEGORIES:
            continue
        entities.append(SberLightEntity(coordinator, device_id))
    # Account-wide indicator colors may arrive after setup. Aura's own display
    # is configured separately through the speaker settings screen.
    if coordinator.indicator_colors and coordinator.indicator_colors.current_colors:
        entities.append(SberIndicatorLight(coordinator))
    else:
        discovered = False

        @callback
        def discover_indicator() -> None:
            nonlocal discovered
            colors = coordinator.indicator_colors
            if not discovered and colors and colors.current_colors:
                discovered = True
                async_add_entities([SberIndicatorLight(coordinator)])

        entry.async_on_unload(coordinator.async_add_listener(discover_indicator))
    async_add_entities(entities)


class SberLightEntity(SberBaseEntity, LightEntity):
    """SberHome light — read/write через Gateway lighting."""

    def __init__(self, coordinator: SberHomeCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id)
        self._config = self._compute_config()
        self._supports_effects = "effect" in self._config.profile().describe()

    def _compute_config(self) -> LightConfig:
        dto = self._device_dto
        return light_config_from_device(dto) if dto is not None else LightConfig()

    def _state(self) -> dict[str, Any]:
        dto = self._device_dto
        if dto is None:
            return {}
        return light_state_from_device(dto, self._config)

    @property
    def is_on(self) -> bool | None:
        return self._state().get("is_on")

    @property
    def brightness(self) -> int | None:
        return self._state().get("brightness")

    @property
    def hs_color(self) -> tuple[float, float] | None:
        if ColorMode.HS not in self.supported_color_modes:
            return None
        return self._state().get("hs_color")

    @property
    def color_temp_kelvin(self) -> int | None:
        if ColorMode.COLOR_TEMP not in self.supported_color_modes:
            return None
        return self._state().get("color_temp_kelvin")

    @property
    def min_color_temp_kelvin(self) -> int:
        return self._config.real_color_temp_range[0]

    @property
    def max_color_temp_kelvin(self) -> int:
        return self._config.real_color_temp_range[1]

    @property
    def supported_color_modes(self) -> set[ColorMode]:
        return {ColorMode(mode) for mode in self._config.color_modes}

    @property
    def color_mode(self) -> ColorMode:
        """Always report one of the modes supported by this lamp."""
        return ColorMode(self._state().get("color_mode", self._config.color_modes[0]))

    @property
    def supported_features(self) -> LightEntityFeature:
        return LightEntityFeature.EFFECT if self._supports_effects else LightEntityFeature(0)

    @property
    def effect_list(self) -> list[str] | None:
        return list(self._config.scene_options) if self._supports_effects else None

    @property
    def effect(self) -> str | None:
        return self._state().get("effect")

    async def async_turn_on(self, **kwargs: Any) -> None:
        effect = kwargs.get(ATTR_EFFECT)
        if effect and self._supports_effects and effect not in self._config.scene_options:
            LOGGER.warning(
                "Unknown effect %r for %s — fallback to plain on", effect, self._device_id
            )
        try:
            bundle = build_light_command(
                self._config,
                self._device_id,
                is_on=True,
                brightness=kwargs.get(ATTR_BRIGHTNESS),
                hs_color=kwargs.get(ATTR_HS_COLOR),
                color_temp_kelvin=kwargs.get(ATTR_COLOR_TEMP_KELVIN),
                white=kwargs.get(ATTR_WHITE),
                effect=effect,
                current_state=self._state(),
            )
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc
        await self._async_send_attrs(bundle)

    async def async_turn_off(self, **kwargs: Any) -> None:
        bundle = build_light_command(self._config, self._device_id, is_on=False)
        await self._async_send_attrs(bundle)


class SberIndicatorLight(CoordinatorEntity[SberHomeCoordinator], LightEntity):
    """Sber-wide LED indicator color (HSV).

    Источник данных: `IndicatorAPI.get()` через `coordinator.indicator_colors`.
    Sber хранит несколько цветов одновременно (`current_colors[]`) — для
    HA-light entity мы редактируем только первый, как «основной» цвет
    индикатора.

    Если IndicatorAPI отвалился (`coordinator._indicator_poll.disabled`),
    entity остаётся в реестре, но `available=False` пока не пройдёт
    очередной успешный poll или manual refresh.
    """

    _attr_has_entity_name = True
    _attr_name = "LED indicator"
    _attr_unique_id = "sberhome_indicator_color"
    _attr_icon = "mdi:led-strip-variant"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_color_mode = ColorMode.HS
    _attr_supported_color_modes = {ColorMode.HS}

    def __init__(self, coordinator: SberHomeCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_device_info = {
            "identifiers": {(DOMAIN, "indicator")},
            "name": "Sber Indicator",
            "manufacturer": "Sberdevices",
            "model": "LED Indicator",
            "entry_type": "service",
        }

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return self.coordinator.indicator_colors is not None and bool(
            self.coordinator.indicator_colors.current_colors
        )

    def _primary_color(self) -> IndicatorColor | None:
        ic = self.coordinator.indicator_colors
        if ic is None or not ic.current_colors:
            return None
        return ic.current_colors[0]

    @property
    def is_on(self) -> bool | None:
        color = self._primary_color()
        if color is None:
            return None
        return color.brightness > 0

    @property
    def brightness(self) -> int | None:
        color = self._primary_color()
        if color is None:
            return None
        return Indicator(color.hue, color.saturation, color.brightness).brightness

    @property
    def hs_color(self) -> tuple[float, float] | None:
        color = self._primary_color()
        if color is None:
            return None
        return (float(color.hue), float(color.saturation))

    async def _set_indicator(self, is_on: bool, **kwargs: Any) -> None:
        current = self._primary_color()
        if current is None:
            return
        indicator = Indicator(current.hue, current.saturation, current.brightness)
        hue, saturation, brightness = indicator.command(
            is_on=is_on,
            hs_color=kwargs.get(ATTR_HS_COLOR),
            brightness=kwargs.get(ATTR_BRIGHTNESS),
        )
        new = IndicatorColor(id=current.id, hue=hue, saturation=saturation, brightness=brightness)
        async with async_translate_cloud_errors(self.coordinator):
            await self.coordinator.async_set_indicator_color(new)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set_indicator(True, **kwargs)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set_indicator(False)
