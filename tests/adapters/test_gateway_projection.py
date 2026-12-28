"""The HACS copy must preserve Gateway semantics with and without typed DTOs."""

from types import SimpleNamespace

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.const import Platform
from homeassistant.exceptions import ServiceValidationError
from salute_client.home.dto import DeviceDto
from salute_mapper.gateway_climate import (
    climate_config_for,
    climate_mode,
)
from salute_mapper.gateway_entities import (
    map_device_to_entities as project,
)
from salute_mapper.gateway_profiles import primary_profile
from salute_mapper.gateway_registry import FEATURES, applies
from salute_mapper.gateway_state import primary_state
from salute_mapper.records import index_pairs

from custom_components.sberhome.adapters.commands import commands
from custom_components.sberhome.adapters.entities import bind_entity, map_device_to_entities
from tests.stereo_fixtures import snapshot


@pytest.mark.parametrize(
    ("image", "readings"),
    [
        (
            "tv",
            [
                {"key": "on_off", "type": "BOOL", "bool_value": False},
                {"key": "volume_int", "type": "INTEGER", "integer_value": "42"},
                {"key": "source", "type": "ENUM", "enum_value": "hdmi1"},
            ],
        ),
        (
            "cat_socket_m",
            [
                {"key": "cur_voltage", "type": "FLOAT", "float_value": 223.5},
                {"key": "on_off", "type": "BOOL", "bool_value": True},
            ],
        ),
        (
            "sensor_pir",
            [
                {"key": "motion_state", "type": "BOOL", "bool_value": True},
                {"key": "pir", "type": "BOOL", "bool_value": False},
            ],
        ),
    ],
)
def test_raw_and_dto_projection_match(image, readings):
    raw = {
        "id": "probe",
        "name": {"name": "Device"},
        "image_set_type": image,
        "reported_state": readings,
    }
    dto = DeviceDto.from_dict(raw)
    actual = map_device_to_entities(dto)
    assert actual and actual == [bind_entity(item) for item in project(raw)]
    if image == "sensor_pir":
        assert (actual[0].state_attribute_key, actual[0].state) == ("pir", "off")


def test_stereo_channels_read_reports_only_and_survive_dto_roundtrip():
    devices = snapshot()
    raw = {uid: d.to_dict() for uid, d in devices.items()}
    homes = dict.fromkeys(devices, "home")
    pair = index_pairs(devices, homes)["P"]
    raw["L"]["desired_state"] = [
        {"key": "position", "type": "ENUM", "enum_value": "right", "last_sync": "2026"}
    ]
    raw["L"].pop("device_info", None)
    assert index_pairs(raw, homes)["P"] == pair
    assert pair.members == (("left", "L"), ("right", "R"))
    for uid in ("L", "R", "P"):
        assert [bind_entity(e) for e in project(raw[uid], pair=pair)] == map_device_to_entities(
            devices[uid], pair=pair
        )
    raw["P"]["reported_state"] = [{"key": "online", "bool_value": False, "enum_value": None}]
    assert project(raw["P"], pair=pair)[1].state == "off"
    raw["P"]["reported_state"] = []
    assert project(raw["P"], pair=pair)[1].state is None
    raw["P"]["reported_state"] = [SimpleNamespace(key="online", value=True)]
    assert project(raw["P"], pair=pair)[1].state == "on"


def test_invalid_numeric_sibling_does_not_hide_report():
    tv = {
        "image_set_type": "tv",
        "attributes": [{"key": "volume_int", "type": "INTEGER"}],
        "reported_state": [
            None,
            {"key": "volume_int", "type": "FLOAT", "float_value": "nan", "integer_value": "25"},
            {"key": "on_off", "type": "BOOL", "bool_value": False, "last_sync": "1970-01-01"},
        ],
        "desired_state": [
            {"key": "on_off", "type": "BOOL", "bool_value": True, "last_sync": "2026-03-01"}
        ],
    }
    (entity,) = project(tv)
    assert entity.state == "on" and entity.attributes["assumed_state"]
    assert entity.attributes["volume_level"] == 0.25
    tv["reported_state"][1].update(integer_value="?", float_value="42.5")
    assert project(tv)[0].attributes["volume_level"] == 0.42


def test_vendor_extensions_stay_available_to_legacy_builders():
    assert commands.switch(device_id="d", state_key="vendor_led", is_on=False)[0].value is False
    assert commands.button_press(device_id="d", key="vendor_press")[0].value is True
    assert commands.select(device_id="d", key="vendor_mode", option="dry")[0].value == "dry"
    assert commands.vacuum(device_id="d", command="return_to_dock")[0].value == "return_to_base"
    assert (
        commands.climate_set_fan_mode(
            device_id="d", fan_mode="quiet", config=climate_config_for("hvac_boiler")
        )[0].value
        == "quiet"
    )
    assert climate_mode("fan", is_on=True) == HVACMode.FAN_ONLY
    assert not primary_profile("vendor").describe()
    state = primary_state("binary_sensor", {"door": True}, frozenset({"door", "on_off"}))
    assert state.state_key == "door" and state.state == "on"


def test_profile_validates_the_options_and_integer_grid_shown_in_ha():
    spec = FEATURES["hvac_humidity_set"]
    assert applies(spec.categories, "hvac_ac") and not applies(spec.categories, "tv")
    assert spec.platform == Platform.NUMBER
    assert commands.number(device_id="d", key="hvac_humidity_set", value=45.0)[0].value == 45
    with pytest.raises(ServiceValidationError):
        commands.number(device_id="d", key="hvac_humidity_set", value=44.0)
    with pytest.raises(ServiceValidationError):
        commands.tv_channel(device_id="d", channel=-1)
    with pytest.raises(ServiceValidationError):
        commands.tv_volume(device_id="d", volume_level=1.1)
    with pytest.raises(ServiceValidationError):
        commands.select(device_id="d", key="position", option="none", options=("left", "right"))


def test_raw_snapshot_and_ha_light_facade_apply_identical_firmware_workarounds():
    from salute_mapper.gateway_light import (
        light_config_from_device,
        light_state_from_device,
    )

    from .test_lights_regression import _make_dt_bulb_e27_m

    raw = _make_dt_bulb_e27_m()
    dto = DeviceDto.from_dict(raw)
    config = light_config_from_device(dto)
    assert config == light_config_from_device(raw)
    assert light_state_from_device(dto, config) == light_state_from_device(raw, config)
    raw["desired_state"] = [
        {"key": "light_mode", "enum_value": "colour"},
        {"key": "light_brightness", "type": "STRING", "string_value": "", "integer_value": "1000"},
        {"key": "light_colour", "color_value": {"h": 0, "s": 100, "v": 0}},
    ]
    state = light_state_from_device(raw, config)
    assert state["hs_color"] == (0, 100) and state["brightness"] == 255
    assert config.command(is_on=True, brightness=0) == {"on_off": False}
    with pytest.raises(ValueError):
        config.command(is_on=True, brightness=256)
    for invalid in ("red", ("red", 50), (361, 0)):
        assert config.profile().action("hs_color", invalid) is None


def test_climate_and_cover_read_the_correct_side_of_the_snapshot():
    from salute_mapper.gateway_openings import cover_state_from_device

    from custom_components.sberhome.adapters.platforms import climate_state_from_dto

    raw = {
        "reported_state": [
            {"key": "temperature", "type": "FLOAT", "float_value": 20.5},
            {"key": "open_percentage", "type": "INTEGER", "integer_value": "15"},
            {"key": "open_state", "type": "ENUM", "enum_value": "opening"},
        ],
        "desired_state": [
            {"key": "on_off", "type": "BOOL", "bool_value": True},
            {"key": "hvac_temp_set", "type": "INTEGER", "integer_value": "23"},
            {"key": "open_percentage", "type": "INTEGER", "integer_value": 100},
        ],
    }
    dto = DeviceDto.from_dict(raw)
    config = climate_config_for("hvac_ac")
    climate = climate_state_from_dto(dto, config)
    assert climate == climate_state_from_dto(raw, config)
    assert climate.current_temperature == 20.5 and climate.target_temperature == 23
    cover = cover_state_from_device(dto)
    assert cover == cover_state_from_device(raw)
    assert cover == ("opening", 15)


def test_legacy_keywords_and_volume_unit_conversion():
    from salute_mapper.gateway_entities import resolve_device_category
    from salute_mapper.gateway_values import VolumeCodec
    from salute_mapper.records import is_stereo_parent

    parent = snapshot()["P"]
    assert is_stereo_parent(dto=parent)
    assert resolve_device_category(dto=parent) == "sber_stereo_pair"
    volume = VolumeCodec()
    assert volume.to_ha(42) == 0.42
    assert volume.to_sber(0.42) == 42


def test_only_writable_controls_accept_options():
    from salute_mapper.gateway_climate import ClimateConfig

    speaker = snapshot()["L"]
    channel = next(
        entity
        for entity in map_device_to_entities(speaker)
        if entity.unique_id == "L_stereo_channel"
    )
    assert not channel.allows_command(speaker)
    with pytest.raises(ServiceValidationError):
        commands.select(device_id="d", key="vendor_mode", option="bad", options=("quiet",))
    with pytest.raises(ValueError, match="integer grid"):
        ClimateConfig(15, 35, 0).profile()


def test_volume_step_and_generic_field_mapping_agree():
    from salute_mapper.gateway_commands import command_field

    from custom_components.sberhome.adapters.commands import commands

    for direction in ("+", "-"):
        (attr,) = commands.tv_volume_step(device_id="tv", direction=direction)
        assert command_field("volume", direction) == (attr.key, "ENUM", attr.enum_value)
    with pytest.raises(ServiceValidationError):
        commands.tv_custom_key(device_id="tv", key="")
