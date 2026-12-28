"""Supply the Gateway DTO constructors to the shared command builders."""

from __future__ import annotations

from typing import Any

from homeassistant.exceptions import ServiceValidationError
from salute_client.home.dto import AttributeValueDto, ColorValue
from salute_mapper.gateway_commands import GatewayCommands
from salute_mapper.gateway_light import LightConfig

commands: GatewayCommands[AttributeValueDto] = GatewayCommands(
    boolean=AttributeValueDto.of_bool,
    integer=AttributeValueDto.of_int,
    floating=AttributeValueDto.of_float,
    enum=AttributeValueDto.of_enum,
    validation_error=ServiceValidationError,
)


def to_attribute(key: str, value: Any) -> AttributeValueDto:
    """Auto-detect type and build AttributeValueDto."""
    if isinstance(value, bool):
        return AttributeValueDto.of_bool(key, value)
    if isinstance(value, int):
        return AttributeValueDto.of_int(key, value)
    if isinstance(value, float):
        return AttributeValueDto.of_float(key, value)
    if isinstance(value, str):
        return AttributeValueDto.of_enum(key, value)
    if key == "light_colour" and isinstance(value, tuple) and len(value) == 3:
        value = ColorValue(hue=value[0], saturation=value[1], brightness=value[2])
    if isinstance(value, ColorValue):
        return AttributeValueDto.of_color(key, value)
    return AttributeValueDto.of_string(key, str(value))


def build_light_command(
    config: LightConfig,
    device_id: str,
    *,
    is_on: bool,
    brightness: int | None = None,
    hs_color: tuple[float, float] | None = None,
    color_temp_kelvin: int | None = None,
    white: int | None = None,
    effect: str | None = None,
    current_state: dict | None = None,
) -> list[AttributeValueDto]:
    """Convert the mapper's ordered command into Gateway DTOs."""
    values = config.command(
        effect=effect,
        is_on=is_on,
        brightness=brightness,
        hs_color=hs_color,
        color_temp_kelvin=color_temp_kelvin,
        white=white,
        current_state=current_state,
    )
    return [to_attribute(key, value) for key, value in values.items()]
