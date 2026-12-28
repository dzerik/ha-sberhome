"""Adapt shared StarOS settings to the enums used by Home Assistant."""

from __future__ import annotations

from dataclasses import dataclass, fields
from typing import TYPE_CHECKING

from homeassistant.const import EntityCategory, Platform
from salute_mapper import staros

if TYPE_CHECKING:
    from salute_client.home.dto.settings import SettingScreenDto


@dataclass(slots=True, frozen=True)
class StarosSettingEntity(staros.StarosSettingEntity):
    """StarOS setting with Home Assistant platform and category."""

    platform: Platform
    entity_category: EntityCategory | None = None


def _adapt(setting: staros.StarosSettingEntity) -> StarosSettingEntity:
    data = {field.name: getattr(setting, field.name) for field in fields(setting)}
    data["platform"] = Platform(setting.platform)
    if setting.entity_category is not None:
        data["entity_category"] = EntityCategory(setting.entity_category)
    return StarosSettingEntity(**data)


def map_settings_screen_to_entities(
    screen: SettingScreenDto, product: str, serial: str
) -> list[StarosSettingEntity]:
    return [
        _adapt(item) for item in staros.map_settings_screen_to_entities(screen, product, serial)
    ]


def build_synthetic_equalizer(
    product: str,
    serial: str,
    *,
    enabled: bool = True,
    bands: list[float] | None = None,
    active_preset: str | None = "user",
) -> list[StarosSettingEntity]:
    items = staros.build_synthetic_equalizer(
        product, serial, enabled=enabled, bands=bands, active_preset=active_preset
    )
    return [_adapt(item) for item in items]
