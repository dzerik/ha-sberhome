"""Тесты HA-сущностей настроек умных колонок Сбера."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.const import STATE_OFF, STATE_ON, EntityCategory, Platform

from custom_components.sberhome.adapters.staros import StarosSettingEntity
from custom_components.sberhome.const import DOMAIN
from custom_components.sberhome.number import SberStarosSettingNumber
from custom_components.sberhome.select import SberStarosSettingSelect
from custom_components.sberhome.switch import SberStarosSettingSwitch


def _coord(spec: StarosSettingEntity) -> MagicMock:
    coord = MagicMock()
    coord.staros_settings_entities = {spec.serial: [spec]}
    coord.last_update_success = True
    coord.async_set_staros_setting = AsyncMock()
    return coord


def _switch_spec(state: str = STATE_ON) -> StarosSettingEntity:
    return StarosSettingEntity(
        platform=Platform.SWITCH,
        unique_id="staros_SN1_child",
        name="Детский режим",
        node_id="child",
        node_type="TOGGLE",
        product="sberboom",
        serial="SN1",
        state=state,
        entity_category=EntityCategory.CONFIG,
    )


def test_switch_reads_state_and_meta():
    spec = _switch_spec(STATE_ON)
    coord = _coord(spec)
    ent = SberStarosSettingSwitch(coord, spec)
    assert ent.unique_id == "staros_SN1_child"
    assert ent.name == "Детский режим"
    assert ent.is_on is True
    assert ent.available is True
    assert ent.entity_category is EntityCategory.CONFIG
    assert (DOMAIN, "SN1") in ent.device_info["identifiers"]
    # Не-эквалайзер настройка — без служебных eq-атрибутов
    assert ent.extra_state_attributes is None


@pytest.mark.asyncio
async def test_pair_settings_follow_confirmed_device_and_late_speakers():
    from salute_client.home.dto.settings import SettingScreenDto

    from custom_components.sberhome.adapters.staros import (
        build_synthetic_equalizer,
        map_settings_screen_to_entities,
    )
    from custom_components.sberhome.number import async_setup_entry

    entry = MagicMock()
    coord = entry.runtime_data
    coord.entities = {"P": []}
    coord.devices = {"P": MagicMock(serial_number="PAIR")}
    coord.stereo_bindings = {}
    screen = SettingScreenDto.from_dict(
        {
            "settings": [
                {
                    "id": "equalizer",
                    "type": "EQUALIZER",
                    "activePreset": "Ровный",
                    "presets": {"Ровный": [0, 0, 0, 0, 0]},
                    "userPreset": {"user": [4, 3, 2, 1, 0]},
                }
            ]
        }
    )
    coord.staros_settings_entities = {
        "PAIR": map_settings_screen_to_entities(screen, "stereopair", "PAIR")
    }
    entities = []
    await async_setup_entry(MagicMock(), entry, entities.extend)
    assert not entities
    discover = coord.async_add_listener.call_args.args[0]
    entry.async_on_unload.assert_called_once_with(coord.async_add_listener.return_value)
    coord.stereo_bindings = {"P": "pair-digest"}
    discover()
    discover()
    assert len(entities) == 5
    assert entities[0].device_info["identifiers"] == {("sber_stereo_pair", "pair-digest")}
    assert entities[0].available

    coord.staros_settings_entities = {
        serial: build_synthetic_equalizer("sberboom-r2", serial) for serial in ("LEFT", "RIGHT")
    }
    discover()
    assert not entities[0].available
    assert len(entities) == 15
    assert ("sber_speaker", "LEFT") in entities[5].device_info["identifiers"]
    assert ("sber_speaker", "RIGHT") in entities[-1].device_info["identifiers"]
    discover()
    assert len(entities) == 15


def test_equalizer_band_exposes_eq_attributes():
    """Полоса эквалайзера отдаёт eq_group/eq_role/index/frequency для фронтенда."""
    spec = StarosSettingEntity(
        platform=Platform.NUMBER,
        unique_id="staros_SN1_equalizer_band_0",
        name="Эквалайзер 60 Гц",
        node_id="equalizer__band_0",
        node_type="EQUALIZER",
        product="sberboom",
        serial="SN1",
        state=1.5,
        eq_group="equalizer",
        eq_role="band",
        eq_band_index=0,
        eq_frequency=60,
    )
    coord = _coord(spec)
    ent = SberStarosSettingNumber(coord, spec)
    attrs = ent.extra_state_attributes
    assert attrs == {
        "eq_group": "equalizer",
        "eq_role": "band",
        "eq_band_index": 0,
        "eq_frequency": 60,
    }


def test_switch_off_and_unavailable_when_missing():
    spec = _switch_spec(STATE_OFF)
    coord = _coord(spec)
    ent = SberStarosSettingSwitch(coord, spec)
    assert ent.is_on is False
    # Дескриптор исчез из координатора → недоступна.
    coord.staros_settings_entities = {}
    assert ent.available is False
    assert ent.is_on is None


@pytest.mark.asyncio
async def test_switch_turn_on_off():
    spec = _switch_spec(STATE_OFF)
    coord = _coord(spec)
    ent = SberStarosSettingSwitch(coord, spec)
    await ent.async_turn_on()
    coord.async_set_staros_setting.assert_awaited_with("SN1", "sberboom", "child", "TOGGLE", True)
    await ent.async_turn_off()
    coord.async_set_staros_setting.assert_awaited_with("SN1", "sberboom", "child", "TOGGLE", False)


def test_select_options_and_current():
    spec = StarosSettingEntity(
        platform=Platform.SELECT,
        unique_id="staros_SN1_theme",
        name="Тема",
        node_id="theme",
        node_type="RADIO_BUTTONS",
        product="sberboom",
        serial="SN1",
        state="dark",
        options=("dark", "light"),
    )
    coord = _coord(spec)
    ent = SberStarosSettingSelect(coord, spec)
    assert ent.options == ["dark", "light"]
    assert ent.current_option == "dark"


@pytest.mark.asyncio
async def test_select_option_write():
    spec = StarosSettingEntity(
        platform=Platform.SELECT,
        unique_id="staros_SN1_theme",
        name="Тема",
        node_id="theme",
        node_type="RADIO_BUTTONS",
        product="sberboom",
        serial="SN1",
        state="dark",
        options=("dark", "light"),
    )
    coord = _coord(spec)
    ent = SberStarosSettingSelect(coord, spec)
    await ent.async_select_option("light")
    coord.async_set_staros_setting.assert_awaited_with(
        "SN1", "sberboom", "theme", "RADIO_BUTTONS", "light"
    )


def test_number_value_and_range():
    spec = StarosSettingEntity(
        platform=Platform.NUMBER,
        unique_id="staros_SN1_vol",
        name="Громкость",
        node_id="vol",
        node_type="SLIDER",
        product="sberboom",
        serial="SN1",
        state=4,
        min_value=0,
        max_value=10,
        step=2,
        unit="%",
    )
    coord = _coord(spec)
    ent = SberStarosSettingNumber(coord, spec)
    assert ent.native_value == 4.0
    assert ent.native_min_value == 0
    assert ent.native_max_value == 10
    assert ent.native_step == 2
    assert ent.native_unit_of_measurement == "%"


@pytest.mark.asyncio
async def test_number_set_value():
    spec = StarosSettingEntity(
        platform=Platform.NUMBER,
        unique_id="staros_SN1_vol",
        name="Громкость",
        node_id="vol",
        node_type="SLIDER",
        product="sberboom",
        serial="SN1",
        state=4,
        min_value=0,
        max_value=10,
    )
    coord = _coord(spec)
    ent = SberStarosSettingNumber(coord, spec)
    await ent.async_set_native_value(7)
    coord.async_set_staros_setting.assert_awaited_with("SN1", "sberboom", "vol", "SLIDER", 7)


@pytest.mark.asyncio
async def test_equalizer_entity_rejects_replaced_pair_and_translates_invalid_writes():
    from dataclasses import replace

    from homeassistant.exceptions import ServiceValidationError

    from custom_components.sberhome.adapters.staros import build_synthetic_equalizer

    spec = replace(build_synthetic_equalizer("sberboom", "PAIR")[2], product="stereopair")
    coord = _coord(spec)
    coord.entities = {"P": []}
    coord.devices = {"P": MagicMock(serial_number="PAIR")}
    coord.stereo_bindings = {"P": "before"}
    ent = SberStarosSettingNumber(coord, spec)
    coord.stereo_bindings = {"P": "after"}
    with pytest.raises(ServiceValidationError) as err:
        await ent.async_set_native_value(1)
    assert err.value.translation_key == "equalizer_changed"
    coord.async_set_staros_setting.assert_not_called()
    coord.stereo_bindings = {"P": "before"}
    coord.async_set_staros_setting.side_effect = ValueError("Invalid equalizer level")
    with pytest.raises(ServiceValidationError) as err:
        await ent.async_set_native_value(0.1)
    assert err.value.translation_key == "equalizer_changed"
    coord.async_set_staros_setting.assert_awaited_once()


@pytest.mark.asyncio
async def test_other_staros_validation_errors_are_not_labeled_equalizer():
    spec = _switch_spec()
    coord = _coord(spec)
    coord.async_set_staros_setting.side_effect = ValueError("other setting")
    with pytest.raises(ValueError, match="other setting"):
        await SberStarosSettingSwitch(coord, spec).async_turn_off()
