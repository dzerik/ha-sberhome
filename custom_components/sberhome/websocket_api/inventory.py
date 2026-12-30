"""Compare MQTT exports with the last complete Gateway poll without requesting a sync."""

from __future__ import annotations

import time
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from ..coordinator import SberHomeCoordinator
from ..devices.origin import export_snapshot, origin_fields
from ._common import get_coordinator

# Normal tree polling with a connected WebSocket runs every ten minutes.
_MAX_AGE = 15 * 60


def _inventory(hass: HomeAssistant, coord: SberHomeCoordinator) -> dict[str, Any]:
    checked = coord.inventory_updated_at
    age = time.time() - checked if checked else _MAX_AGE
    homes = {h.id: h.name or h.id for h in coord.state_cache.get_homes() if h.id}
    result: dict[str, Any] = {
        "homes": [{"id": uid, "name": name} for uid, name in homes.items()],
        "checked_at": checked,
        "valid_for": 0,
        "reason": coord.inventory_error,
        "found": {},
        "missing": [],
    }
    if coord.inventory_error:
        return result
    if not homes or not 0 <= age < _MAX_AGE:
        result["reason"] = "stale"
        return result

    devices = coord.devices
    snapshot = export_snapshot(hass, devices)
    # The Bridge panel identifies exports by entity_id only.
    if len(snapshot.bridges) != 1 or (bridge := snapshot.bridges[0]) is None:
        result["reason"] = "bridge"
        return result
    root = bridge.controller(snapshot.rows)
    if root is None:
        result["reason"] = "controller"
        return result
    exports = snapshot.index

    # Only the mapper's exact controller + entity match is evidence. A plain name,
    # room or serial match (or even a complete product signature) is insufficient.
    complete = True
    found: dict[str, str] = {}
    for uid, dto in devices.items():
        if dto.parent_id != root.key:
            continue
        origin = exports.resolve({"id": uid})
        home_id = coord.state_cache.device_home_id(uid)
        if origin.reason != "mqtt_external_id" or not origin.source or home_id not in homes:
            complete = False
            continue
        raw = coord.state_cache.get_raw_payload(uid)
        if origin_fields(hass, exports, dto, raw, None)["loop_status"] == "conflict":
            complete = False
            continue
        found[origin.source] = home_id
    result.update(
        valid_for=_MAX_AGE - age,
        found=found,
        missing=sorted(bridge.absent(snapshot.rows).difference(found)) if complete else [],
    )
    return result


@websocket_api.websocket_command({vol.Required("type"): "sberhome/bridge_inventory"})
@callback
def ws_bridge_inventory(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return entity-to-home references, never controller logins or raw Gateway IDs."""
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    connection.send_result(msg["id"], _inventory(hass, coord))
