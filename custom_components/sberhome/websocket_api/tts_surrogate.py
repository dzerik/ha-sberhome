"""WS endpoints для UI tab «🔊 TTS» (status / ensure / test).

🧪 EXPERIMENTAL. См. CHANGELOG v5.6.0 + spec.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant

from ..runtime.action_errors import async_error_message
from ._common import get_coordinator, stereo_channel

_LOGGER = logging.getLogger(__name__)


def _name_to_str(name: Any) -> str:
    """Достать человекочитаемое имя из ``DeviceDto.name`` (``NameDto`` или None).

    Sber wire даёт `name: {name: "Люстра", defaultName: "", names: {}}`;
    пустое имя заменяется именем по умолчанию.
    """
    if name is None:
        return ""
    return str(name.name or name.default_name or "")


def _serialize_speaker(dto: Any, device_id: str, coord: Any = None) -> dict[str, Any]:
    """DeviceDto + id → JSON-friendly dict для UI."""
    name = _name_to_str(getattr(dto, "name", None)) or device_id
    # `reported_value` — реальный method на DeviceDto; для unit-test mocks
    # (где dto = MagicMock) тоже работает по сигнатуре.
    online = dto.reported_value("online") if hasattr(dto, "reported_value") else None
    speaker = {"id": device_id, "name": name, "online": online}
    if coord is not None and (channel := stereo_channel(coord, dto)):
        speaker.update(channel=channel, pair_name=coord.devices[dto.parent_id].display_name)
    return speaker


@websocket_api.websocket_command({vol.Required("type"): "sberhome/tts_surrogate/status"})
@websocket_api.async_response
async def ws_status_tts_surrogate(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Keep the panel endpoint, reporting native TTS without scenario discovery."""
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_result(msg["id"], {"homes": []})
        return
    from salute_mapper.gateway_entities import resolve_device_category

    from ..tts_surrogate.service import SBER_SPEAKER_CATEGORY

    cache = coord.state_cache
    devices = cache.get_all_devices()
    homes_payload = [
        {
            "home_id": home.id,
            "name": home.name or "",
            "scenario_id": None,
            "mode": "native",
            "speakers": [
                _serialize_speaker(dto, uid, coord)
                for uid, dto in devices.items()
                if cache.device_home_id(uid) == home.id
                and resolve_device_category(dto) == SBER_SPEAKER_CATEGORY
            ],
        }
        for home in cache.get_homes()
    ]
    connection.send_result(msg["id"], {"homes": homes_payload, "mode": "native"})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/tts_surrogate/ensure",
        vol.Required("home_id"): str,
    }
)
@websocket_api.async_response
async def ws_ensure_tts_surrogate(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Legacy panel compatibility: validate targets without creating a scenario."""
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_result(msg["id"], {"ok": False, "error": "integration not loaded"})
        return
    try:
        sc_id = await coord.tts_service.get_surrogate_id(msg["home_id"])
    except Exception as err:
        _LOGGER.exception("ws ensure_tts_surrogate failed")
        connection.send_result(
            msg["id"], {"ok": False, "error": await async_error_message(hass, err)}
        )
        return
    connection.send_result(msg["id"], {"ok": True, "scenario_id": sc_id, "mode": "native"})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/tts_surrogate/test",
        vol.Required("home_id"): str,
        vol.Required("message"): str,
        vol.Optional("device_ids"): [str],
    }
)
@websocket_api.async_response
async def ws_test_tts_surrogate(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Native speech; latency measures acknowledgement, not speech completion."""
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_result(msg["id"], {"ok": False, "error": "integration not loaded"})
        return
    started = time.monotonic()
    try:
        await coord.tts_service.send(
            msg["home_id"],
            msg["message"],
            msg.get("device_ids"),
        )
    except Exception as err:
        _LOGGER.exception("ws test_tts_surrogate failed")
        connection.send_result(
            msg["id"], {"ok": False, "error": await async_error_message(hass, err)}
        )
        return
    latency_ms = int((time.monotonic() - started) * 1000)
    connection.send_result(msg["id"], {"ok": True, "latency_ms": latency_ms})
