"""Чтение состояния штор, обратный маппинг режимов климата и реестр FeatureRule."""

from __future__ import annotations

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.components.cover import CoverState
from salute_client.home.dto import DeviceDto
from salute_mapper.gateway_climate import map_hvac_mode_to_sber
from salute_mapper.gateway_openings import cover_state_from_device
from salute_mapper.gateway_registry import FEATURES


def _curtain(reported: list[dict]) -> DeviceDto:
    dto = DeviceDto.from_dict(
        {"id": "curtain-1", "image_set_type": "cat_curtain", "reported_state": reported}
    )
    assert dto is not None
    return dto


@pytest.mark.parametrize(
    ("open_state", "expected"),
    [
        ("opened", CoverState.OPEN),
        ("close", CoverState.CLOSED),
        ("opening", CoverState.OPENING),
        ("closing", CoverState.CLOSING),
        ("jammed", CoverState.CLOSED),
    ],
)
def test_cover_state_from_dto_maps_open_state(open_state, expected):
    state, position = cover_state_from_device(
        _curtain(
            [
                {"key": "open_state", "type": "ENUM", "enum_value": open_state},
                {"key": "open_percentage", "type": "INTEGER", "integer_value": "35"},
            ]
        )
    )
    assert state == expected
    assert position == 35


def test_cover_state_without_reports_is_closed_with_unknown_position():
    state, position = cover_state_from_device(_curtain([]))
    assert state == CoverState.CLOSED
    assert position is None


@pytest.mark.parametrize(
    ("ha_mode", "sber"),
    [
        (None, None),
        (HVACMode.OFF, None),
        (HVACMode.COOL, "cool"),
        (HVACMode.FAN_ONLY, "fan_only"),
        (HVACMode.HEAT_COOL, "heat_cool"),
    ],
)
def test_map_hvac_mode_to_sber(ha_mode, sber):
    assert map_hvac_mode_to_sber(ha_mode) == sber


def test_feature_spec_for_known_and_unknown():
    assert FEATURES["battery_percentage"].platform == "sensor"
    assert FEATURES.get("no_such_feature") is None
