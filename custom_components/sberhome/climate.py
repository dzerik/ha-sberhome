"""Support for SberHome HVAC."""

from __future__ import annotations

from typing import Any

from homeassistant.components.climate import (
    ATTR_TEMPERATURE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from salute_mapper.gateway_climate import ClimateConfig, climate_config_for
from salute_mapper.gateway_entities import resolve_device_category

from .adapters.commands import commands
from .adapters.platforms import climate_state_from_dto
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
    entities: list[SberClimateEntity] = []
    for device_id, dto in coordinator.enabled_devices.items():
        category = resolve_device_category(dto)
        if category is None:
            continue
        config = climate_config_for(category, dto)
        if config is None:
            continue
        entities.append(SberClimateEntity(coordinator, device_id, config))
    async_add_entities(entities)


class SberClimateEntity(SberBaseEntity, ClimateEntity):
    """Universal HVAC entity — read через climate_state_from_dto."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(
        self,
        coordinator: SberHomeCoordinator,
        device_id: str,
        config: ClimateConfig,
    ) -> None:
        super().__init__(coordinator, device_id)
        self._config = config
        profile = config.profile()
        low, high, step = profile.limits["target_temperature"]
        self._attr_min_temp = low
        self._attr_max_temp = high
        self._attr_target_temperature_step = step
        choices = profile.choices
        self._attr_hvac_modes = [HVACMode(mode) for mode in choices["hvac_mode"]]

        features = (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )
        if "fan_mode" in choices:
            features |= ClimateEntityFeature.FAN_MODE
            self._attr_fan_modes = list(choices["fan_mode"])
        self._attr_supported_features = features

    def _state(self):
        dto = self._device_dto
        if dto is None:
            return None
        return climate_state_from_dto(dto, self._config)

    @property
    def hvac_mode(self) -> HVACMode:
        s = self._state()
        return s.hvac_mode if s else HVACMode.OFF

    @property
    def native_target_temperature(self) -> float | None:
        s = self._state()
        return s.target_temperature if s else None

    @property
    def native_current_temperature(self) -> float | None:
        s = self._state()
        return s.current_temperature if s else None

    if not hasattr(ClimateEntity, "native_target_temperature"):
        # Older Core versions read these names directly.
        _attr_temperature_unit = _attr_native_temperature_unit
        current_temperature = native_current_temperature
        target_temperature = native_target_temperature

    @property
    def fan_mode(self) -> str | None:
        s = self._state()
        return s.fan_mode if s else None

    async def _send_climate_command(self, key: str, value: object) -> None:
        try:
            attrs = commands.climate_command(config=self._config, key=key, value=value)
        except ValueError as exc:
            raise HomeAssistantError(str(exc)) from exc
        await self._async_send_attrs(attrs)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._send_climate_command("hvac_mode", hvac_mode)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        if (temp := kwargs.get(ATTR_TEMPERATURE)) is not None:
            await self._send_climate_command("target_temperature", temp)

    async def async_set_fan_mode(self, fan_mode: str) -> None:
        if self._attr_supported_features & ClimateEntityFeature.FAN_MODE:
            await self._send_climate_command("fan_mode", fan_mode)

    async def async_turn_on(self) -> None:
        await self._send_climate_command("on_off", True)

    async def async_turn_off(self) -> None:
        await self._send_climate_command("on_off", False)
