"""Gateway snapshot with no identifiers from a real installation."""

from custom_components.sberhome.aiosber.dto import DeviceDto
from custom_components.sberhome.aiosber.dto.union import UnionDto
from custom_components.sberhome.aiosber.service.state_cache import StateCache

DIGEST = "504644658c6af35ed0548beb"


def member(uid="L", serial="a" * 24, channel="left", parent="P", **kwargs):
    return DeviceDto.from_dict(
        {
            "id": uid,
            "parent_id": parent,
            "serial_number": serial,
            "name": {"name": "Boom"},
            "group_ids": ["home"],
            "device_info": {"model": "sberboom-r2"},
            "image_set_type": "dt_boom_r2_xmas_dark_blue_s",
            "reported_state": [
                {"key": "position", "type": "ENUM", "enum_value": channel},
                {"key": "online", "type": "BOOL", "bool_value": True},
            ],
            **kwargs,
        }
    )


def parent(**kwargs):
    return DeviceDto.from_dict(
        {
            "id": "P",
            "serial_number": "cloud-uuid",
            "name": {"name": "Стерео"},
            "group_ids": ["room"],
            "device_info": {"model": "stereopair"},
            "image_set_type": "dt_stereopair_r2_dark_blue_dark_blue_s",
            "children": {"count": "0", "limit": "2"},
            "full_categories": [{"slug": "default"}],
            "reported_state": [
                {"key": key, "type": "BOOL", "bool_value": True}
                for key in ("online", "staros_volume", "on_off", "staros_ready")
            ],
            **kwargs,
        }
    )


def snapshot(**overrides):
    devices = {
        "P": parent(),
        "R": member("R", "b" * 24, "right"),
        "L": member(),
        "U": member("U", "c" * 24, "none", ""),
        "V": member("V", "d" * 24, "none", None),
        **overrides,
    }
    return {k: v for k, v in devices.items() if v}


def populate(cache: StateCache, **overrides):
    cache.update_from_flat(
        homes=[UnionDto(id="home")],
        rooms=[UnionDto(id="room", parent_id="home", name="Room")],
        groups=[],
        devices=list(snapshot(**overrides).values()),
    )


def cloud_snapshot(fake_cloud, **overrides):
    fake_cloud.homes[0]["id"] = "home"
    fake_cloud.rooms[0].update(id="room", parent_id="home")
    fake_cloud.devices = [dto.to_dict() for dto in snapshot(**overrides).values()]
