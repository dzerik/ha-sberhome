"""Devices WS endpoints — list all Sber devices + detail."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from ..aiosber.dto.device import DeviceDto
from ..aiosber.dto.union import UnionType
from ..attr_labels import attr_label
from ..const import DOMAIN, STEREO_MERGE_DOMAIN
from ..sbermap import resolve_device_category
from ..stereo_entities import member_links, sboom_player
from ._common import find_ha_device, get_coordinator, stereo_channel


def _reported_value(av: dict[str, Any]) -> Any:
    """Текущее значение атрибута из reported_state по его типу."""
    t = av.get("type")
    if t == "BOOL":
        return av.get("bool_value")
    if t == "INTEGER":
        try:
            return int(av.get("integer_value") or 0)
        except (TypeError, ValueError):
            return None
    if t == "FLOAT":
        return av.get("float_value")
    if t == "ENUM":
        return av.get("enum_value")
    if t == "COLOR":
        return av.get("color_value")
    return av.get("string_value")


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/device_write_schema",
        vol.Required("device_id"): str,
        vol.Optional("include_readonly", default=False): bool,
    }
)
@callback
def ws_device_write_schema(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Схема писабельных атрибутов устройства — для генерации формы действия.

    Редактор сценариев вместо ручного JSON рисует форму по возможностям:
    BOOL→toggle, INTEGER/FLOAT+range→slider, ENUM→dropdown, COLOR→picker.
    Источник — сырой payload (`attributes[]` с range/enum + `commands`).
    """
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return

    raw = coord.state_cache.get_raw_payload(msg["device_id"]) or {}
    writable = {c.get("key") for c in (raw.get("commands") or []) if c.get("key")}
    if msg["device_id"] in getattr(coord, "stereo_pairs", {}):
        writable.clear()
    current = {av.get("key"): _reported_value(av) for av in (raw.get("reported_state") or [])}
    lang = hass.config.language or "ru"

    fields: list[dict[str, Any]] = []
    for attr in raw.get("attributes") or []:
        key = attr.get("key")
        if key not in writable and not msg.get("include_readonly", False):
            continue
        field: dict[str, Any] = {
            "key": key,
            "label": attr_label(key, lang),
            "type": attr.get("type"),
            "current": current.get(key),
        }
        int_range = (attr.get("int_values") or {}).get("range")
        if int_range:
            field["range"] = int_range
            field["unit"] = (attr.get("int_values") or {}).get("unit") or None
        float_range = (attr.get("float_values") or {}).get("range")
        if float_range:
            field["frange"] = float_range
        enum_values = (attr.get("enum_values") or {}).get("values")
        if enum_values:
            field["enum"] = enum_values
        color_values = attr.get("color_values")
        if color_values:
            color: dict[str, Any] = {}
            for comp in ("h", "s", "v"):
                cr = color_values.get(comp)
                if cr:
                    color[comp] = {
                        "min": cr.get("min"),
                        "max": cr.get("max"),
                        "step": cr.get("step") or 1,
                    }
            if color:
                field["color"] = color
        fields.append(field)

    connection.send_result(msg["id"], {"device_id": msg["device_id"], "fields": fields})


def _device_groups(coord: Any, dto: DeviceDto) -> list[dict[str, str]]:
    """Кастомные группы (group_type=GROUP) устройства — [{id, name}].

    Комнаты/дома (ROOM/HOME) из ``group_ids`` отфильтрованы: комната у
    устройства показывается отдельным полем ``room_name``.
    """
    out: list[dict[str, str]] = []
    for gid in dto.group_ids or []:
        group = coord.state_cache.get_group(gid)
        if group is not None and group.group_type is UnionType.GROUP:
            out.append({"id": gid, "name": group.name or gid})
    return out


# Известные HA→Sber мосты — устройства с такими значениями manufacturer
# в device_info.model.manufacturer пришли в Sber из HA-инсталляций.
BRIDGE_MANUFACTURERS: frozenset[str] = frozenset({"HA-SberBridge"})


def _bridge_info(dto: DeviceDto, hass: HomeAssistant) -> dict[str, Any]:
    """Detect HA→Sber bridge marker + own-loop в одном HA.

    `is_bridge` — устройство пришло в Sber из ЛЮБОЙ HA-инсталляции
    (детекция по manufacturer в device_info).

    `is_own_loop` — это устройство пришло из ЭТОГО HA, импортировать его
    обратно создаст routing-loop.
    """
    manufacturer = dto.device_info.manufacturer if dto.device_info else None
    is_bridge = manufacturer in BRIDGE_MANUFACTURERS

    is_own_loop = False
    if is_bridge and dto.id and "." in dto.id:
        registry = er.async_get(hass)
        entry = registry.async_get(dto.id)
        is_own_loop = entry is not None and entry.platform != DOMAIN

    return {
        "manufacturer": manufacturer,
        "is_bridge": is_bridge,
        "bridge_name": manufacturer if is_bridge else None,
        "is_own_loop": is_own_loop,
    }


def _entities_summary(entities: list) -> list[dict[str, Any]]:
    """Compact entity list for panel table — platform + unique_id + state."""
    return [
        {
            "platform": str(e.platform),
            "unique_id": e.unique_id,
            "name": e.name,
            "state": _serialize(e.state),
            "device_class": str(e.device_class) if e.device_class else None,
            "unit": e.unit_of_measurement,
        }
        for e in entities
    ]


def _serialize(value: Any) -> Any:
    """JSON-friendly serialization для VacuumActivity / HVACMode etc."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (tuple, list)):
        return [_serialize(v) for v in value]
    if isinstance(value, dict):
        return {k: _serialize(v) for k, v in value.items()}
    return str(value)


def _stereo_fields(hass: HomeAssistant, coord: Any, uid: str, dto: DeviceDto) -> dict[str, Any]:
    if channel := stereo_channel(coord, dto):
        parent = coord.devices[dto.parent_id]
        return {
            "stereo": {
                "channel": channel,
                "parent_id": dto.parent_id,
                "parent_name": parent.display_name,
            }
        }
    if uid not in getattr(coord, "stereo_pairs", {}):
        return {}
    pair = coord.stereo_pairs[uid]
    if not pair.pair_id:
        return {"stereo": {"status": pair.status}}
    members = []
    for channel, child_id in pair.members:
        member = coord.devices[child_id]
        members.append(
            {
                "device_id": child_id,
                "channel": channel,
                "name": member.display_name,
                **member_links(hass, member.serial_number),
            }
        )
    data = {"status": pair.status, "pair_id": pair.pair_id, "members": members}
    if device := find_ha_device(hass, coord, uid):
        data["ha_device_id"] = device.id
    player = sboom_player(
        hass, (STEREO_MERGE_DOMAIN, pair.pair_id), f"sboom_ha_stereo_{pair.pair_id}"
    )
    if player:
        data.update(
            player_entity_id=player.entity_id,
            player_disabled=player.disabled,
            player_device_id=player.device_id,
        )
    return {"stereo": data}


@websocket_api.websocket_command({vol.Required("type"): "sberhome/get_devices"})
@callback
def ws_get_devices(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return ALL Sber devices + per-device enabled flag + entity count."""
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return

    enabled = coord.enabled_device_ids
    out: list[dict[str, Any]] = []
    for device_id, dto in coord.devices.items():
        category = resolve_device_category(dto)
        ents = coord.entities.get(device_id, [])
        is_enabled = enabled is None or device_id in enabled
        bridge = _bridge_info(dto, hass)
        ha_device = find_ha_device(hass, coord, device_id)
        ha_area_id = ha_device.area_id if ha_device else None
        # Иконка из Sber CDN: предпочитаем list_on (маленький square icon),
        # fallback на cards_3d_on (тоже small). Полный URL строится фронтом.
        raw = coord.state_cache.get_raw_payload(device_id) or {}
        images = raw.get("images", {}) if isinstance(raw, dict) else {}
        icon_path = (
            images.get("list_on")
            or images.get("cards_3d_on")
            or images.get("launcher_small_box_on")
        )
        out.append(
            {
                "device_id": device_id,
                **_stereo_fields(hass, coord, device_id, dto),
                "name": dto.display_name or device_id,
                "image_set_type": dto.image_set_type,
                "category": category,
                "model": dto.device_info.model if dto.device_info else None,
                "manufacturer": bridge["manufacturer"],
                "is_bridge": bridge["is_bridge"],
                "bridge_name": bridge["bridge_name"],
                "is_own_loop": bridge["is_own_loop"],
                "sw_version": dto.sw_version,
                "serial_number": dto.serial_number,
                "room_id": coord.state_cache.device_room_id(device_id),
                "room_name": coord.state_cache.device_room(device_id),
                "home_id": coord.state_cache.device_home_id(device_id),
                "home_name": coord.state_cache.device_home_name(device_id),
                # Комната у устройства одна (room_name), а кастомных групп
                # (group_type=GROUP) может быть несколько.
                "groups": _device_groups(coord, dto),
                "features": [av.key for av in dto.reported_state if av.key],
                "connection_type": (
                    str(dto.connection_type.value) if dto.connection_type else None
                ),
                "enabled": is_enabled,
                "entity_count": len(ents),
                "platforms": sorted({str(e.platform) for e in ents}),
                "ha_area_id": ha_area_id,
                "icon_path": icon_path,
            }
        )

    connection.send_result(
        msg["id"],
        {
            "devices": out,
            "configured": enabled is not None,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/device_detail",
        vol.Required("device_id"): str,
    }
)
@callback
def ws_device_detail(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return full DTO + entities + raw reported/desired state for one device."""
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return

    device_id = msg["device_id"]
    dto = coord.devices.get(device_id)
    if dto is None:
        connection.send_error(msg["id"], "not_found", f"Device {device_id} not found")
        return

    # Raw payload от Sber Gateway — без пост-обработки. Для debug/issue
    # reporting пользователь может скопировать это и приложить к багрепорту.
    raw_payload = coord.state_cache.get_raw_payload(device_id)

    connection.send_result(
        msg["id"],
        {
            "device_id": device_id,
            **_stereo_fields(hass, coord, device_id, dto),
            "name": dto.display_name,
            "image_set_type": dto.image_set_type,
            "category": resolve_device_category(dto),
            "model": dto.device_info.model if dto.device_info else None,
            "sw_version": dto.sw_version,
            "serial_number": dto.serial_number,
            "home_id": coord.state_cache.device_home_id(device_id),
            "home_name": coord.state_cache.device_home_name(device_id),
            "room_id": coord.state_cache.device_room_id(device_id),
            "room_name": coord.state_cache.device_room(device_id),
            "reported_state": [
                {
                    "key": av.key,
                    "type": str(av.type) if av.type else None,
                    "bool_value": av.bool_value,
                    "integer_value": av.integer_value,
                    "float_value": av.float_value,
                    "string_value": av.string_value,
                    "enum_value": av.enum_value,
                }
                for av in dto.reported_state
            ],
            "desired_state": [
                {
                    "key": av.key,
                    "type": str(av.type) if av.type else None,
                    "bool_value": av.bool_value,
                    "integer_value": av.integer_value,
                    "float_value": av.float_value,
                    "string_value": av.string_value,
                    "enum_value": av.enum_value,
                }
                for av in dto.desired_state
            ],
            "ha_entities": _entities_summary(coord.entities.get(device_id, [])),
            "raw_payload": raw_payload,
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/refetch_device",
        vol.Required("device_id"): str,
    }
)
@websocket_api.async_response
async def ws_refetch_device(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """GET /devices/{id} — individual refresh из Sber (bypass batch tree).

    Если batch `/device_groups/tree` отдаёт stale значения для c2c-устройств
    (Tuya-bridge), этот endpoint дёргает single-device API напрямую —
    так же как делает мобильное приложение Sber.
    """
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return

    device_id = msg["device_id"]
    try:
        raw = await coord.client.devices.get_raw(device_id)
    except Exception as err:
        connection.send_error(msg["id"], "fetch_failed", str(err))
        return

    connection.send_result(msg["id"], {"device_id": device_id, "raw_payload": raw})
