"""Passive discovery may enrich an existing profile without rewriting registry IDs."""

from salute_client.home.dto.device import DeviceDto
from salute_mapper.discovery import (
    discover,
    identify_mdns,
    identify_staros,
)
from salute_mapper.gateway_entities import resolve_device_category

from custom_components.sberhome.devices.origin import discovery_fields


def test_aura_without_image_and_non_sber_tv():
    raw = {
        "device_info": {"manufacturer": "SberDevices", "model": "aura", "product_id": "aura"},
        "full_categories": [{"slug": "default"}],
        "attributes": [{"key": "call_status"}],
        "commands": [{"key": "staros_volume"}],
        "reported_state": [{"key": "call_status", "last_sync": "1970-01-01T00:00:00Z"}],
    }
    dto = DeviceDto.from_dict(raw)
    assert resolve_device_category(dto) == "sber_speaker"
    profile = discovery_fields(dto, raw)
    assert profile["display_model"] == "СберБум 2.0"
    assert profile["commands"] == profile["attributes"] == profile["uninitialized"] == 1
    tv = {
        "device_info": {"manufacturer": "TCL", "model": "BeyondTV2", "product_id": "aura"},
        "full_categories": [{"slug": "tv"}],
        "image_set_type": "cat_tv_l",
    }
    dto = DeviceDto.from_dict(tv)
    assert resolve_device_category(dto) == "tv"
    assert discovery_fields(dto, tv)["family"] is None
    tv.pop("image_set_type")
    tv.pop("full_categories")
    assert resolve_device_category(DeviceDto.from_dict(tv)) is None


def test_r2s_are_different_devices_even_with_the_same_product():
    rows = [{"serial_number": serial} for serial in ("left", "right")]
    mdns = [{b"id": side.encode(), b"type": b"sberboom-r2"} for side in ("left", "right")]
    staros = [{"serialNumber": "left", "product": "sberboom-r2"}]
    pair = {
        "device_info": {"model": "stereopair"},
        "image_set_type": "dt_stereopair_r2_s",
        "serial_number": "left",
    }
    a, b, p = discover([*rows, pair], staros=staros, mdns=mdns)
    assert a.display_model == b.display_model == "SberBoom Home"
    assert a.model_source == "staros.product" and b.model_source == "mdns.type"
    assert p.kind == "stereo_pair" and not p.product
    assert identify_mdns(mdns[0]).kind == identify_staros(staros[0]).kind == "speaker"
    assert discover(rows, mdns=mdns * 2)[0].conflicts
    assert discover(rows * 2, mdns=mdns)[0].conflicts
    assert discover(rows, mdns=mdns, staros=[{"serialNumber": "left", "product": "aura"}])[
        0
    ].conflicts
