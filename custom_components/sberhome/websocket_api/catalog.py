"""On-demand scenario ideas. Cloud payloads never become executable actions."""

from __future__ import annotations

import asyncio
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant
from salute_client.exceptions import ApiError, SberError

from ._common import get_coordinator


def _text(value: object) -> str:
    return value.strip()[:256] if isinstance(value, str) else ""


@websocket_api.websocket_command({vol.Required("type"): "sberhome/scenario_templates"})
@websocket_api.async_response
async def ws_scenario_templates(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return display text only. Incompatible catalogs don't block local templates."""
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    api = coord.client.scenario_templates
    catalogs = {
        "hide": api.list_hidden,
        "short": api.list_short,
        "device": api.list_device,
        "group": api.list_group,
        "rooms": api.list_rooms,
        "screen": api.list_screen,
    }
    missing: dict[str, int] = {}
    seen: set[str] = set()
    items: list[dict[str, Any]] = []
    for category, fetch in catalogs.items():
        try:
            async with asyncio.timeout(4):
                rows = await fetch()
        except (SberError, ValueError, TimeoutError) as err:
            missing[category] = err.status_code if isinstance(err, ApiError) else 0
            continue
        for row in rows:
            name = _text(row.get("name")) or _text(row.get("title"))
            key = _text(row.get("id")) or _text(row.get("template_id")) or name
            if category == "hide":
                seen.add(key)
                continue
            if not name or key in seen or len(items) >= 100:
                continue
            seen.add(key)
            phrases = row.get("phrases")
            items.append(
                {
                    "name": name[:100],
                    "category": category,
                    "description": _text(row.get("description")),
                    "phrases": [_text(p) for p in phrases if _text(p)][:5]
                    if isinstance(phrases, list)
                    else [],
                }
            )
    connection.send_result(msg["id"], {"items": items, "unavailable": missing})
