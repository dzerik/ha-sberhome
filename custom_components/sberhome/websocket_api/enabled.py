"""Device picker: opt-in enabled device set management (PR #12)."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from salute_mapper.gateway_entities import resolve_device_category

from ._common import find_ha_device, get_coordinator


def _unsupported_device_ids(coord, device_ids) -> list[str]:
    """Return device_ids из списка, которые не имеют Sber-категории.

    Устройства с unknown category не создают ни одной HA entity (см.
    `map_device_to_entities` → empty list), поэтому их enable — шум без
    эффекта. Блокируем, чтобы пользователь не ловил "0 entities" сюрприз.
    """
    bad: list[str] = []
    for dev_id in device_ids:
        dto = coord.devices.get(dev_id)
        if dto is None:
            continue
        if resolve_device_category(dto) is None:
            bad.append(dev_id)
    return bad


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/set_enabled",
        vol.Required("device_ids"): [str],
    }
)
@websocket_api.async_response
async def ws_set_enabled(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Set the full enabled-device list (replace previous)."""
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    bad = _unsupported_device_ids(coord, msg["device_ids"])
    if bad:
        connection.send_error(
            msg["id"],
            "unsupported_category",
            f"Unsupported device category, cannot enable: {', '.join(bad)}",
        )
        return
    await coord.async_set_enabled_device_ids(msg["device_ids"])
    connection.send_result(
        msg["id"],
        {"success": True, "enabled_count": len(msg["device_ids"])},
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/toggle_device",
        vol.Required("device_id"): str,
        vol.Required("enabled"): bool,
    }
)
@websocket_api.async_response
async def ws_toggle_device(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Toggle a single device on/off в enabled list."""
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    if msg["enabled"] and _unsupported_device_ids(coord, [msg["device_id"]]):
        connection.send_error(
            msg["id"],
            "unsupported_category",
            "Unsupported device category — cannot connect to Home Assistant",
        )
        return
    # Точечное изменение, а не перезапись списка целиком. В сохранённом выборе
    # могут лежать устройства, которых сейчас нет в выдаче (офлайн, другой дом);
    # пересборка списка из видимого вычёркивала бы их при каждом клике.
    if msg["enabled"]:
        await coord.async_enable_device(msg["device_id"])
    else:
        await coord.async_disable_device(msg["device_id"])
    connection.send_result(
        msg["id"],
        {
            "success": True,
            "enabled": msg["enabled"],
            "total_enabled": len(coord.enabled_device_uids or set()),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/set_device_area",
        vol.Required("device_id"): str,
        vol.Required("area_id"): vol.Any(str, None),
        vol.Optional("sync_room"): {
            vol.Required("home_id"): vol.Any(str, None),
            vol.Required("room_id"): str,
            vol.Required("room_name"): str,
            vol.Required("create"): bool,
        },
    }
)
@websocket_api.async_response
async def ws_set_device_area(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Assign HA area (or remove) to device by Sber device_id.

    Находит HA device в device_registry по identifier (перебираем
    serial_number → dto.id → sber_device_id — логика идентична
    entity.SberHomeEntity.device_info) и обновляет area_id.
    Если area_id=None — убирает привязку к комнате.
    Если device не в HA (отключён) — возвращает error.
    """
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    ha_device = find_ha_device(hass, coord, msg["device_id"])
    if ha_device is None:
        connection.send_error(
            msg["id"],
            "device_not_in_ha",
            "Device not registered in HA (подключи сначала)",
        )
        return
    area_id = msg["area_id"]
    if "sync_room" in msg:
        # Check the preview and write in the same event-loop turn. Never undo
        # another user's assignment or create a room for a stale selection.
        source = msg["sync_room"]
        uid = msg["device_id"]
        cache = coord.state_cache
        enabled = coord.enabled_device_ids
        areas = ar.async_get(hass)
        name = source["room_name"].strip()
        if (
            ha_device.area_id is not None
            or uid not in coord.devices
            or (enabled is not None and uid not in enabled)
            or not source["room_id"]
            or not name
            or cache.device_home_id(uid) != source["home_id"]
            or cache.device_room_id(uid) != source["room_id"]
            or cache.device_room(uid) != source["room_name"]
            or source["create"] != (area_id is None)
            or (area_id is not None and areas.async_get_area(area_id) is None)
        ):
            connection.send_error(msg["id"], "area_changed", "Check the room and area again")
            return
        if source["create"]:
            area_id = areas.async_get_or_create(name).id
    device_registry = dr.async_get(hass)
    device_registry.async_update_device(ha_device.id, area_id=area_id)
    connection.send_result(
        msg["id"],
        {"success": True, "ha_device_id": ha_device.id, "area_id": area_id},
    )
