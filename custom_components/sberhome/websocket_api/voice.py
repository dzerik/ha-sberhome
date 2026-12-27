"""Bounded voice command endpoints used by the SberHome panel."""

from __future__ import annotations

import base64
import binascii
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from salute_client.audio.voice import MAX_SOURCE_BYTES
from salute_mapper.gateway_entities import resolve_device_category

from ..audio.voice_commands import tts_engines
from ..const import DOMAIN
from ..runtime.action_errors import async_error_message
from ..tts_surrogate.service import SBER_SPEAKER_CATEGORY
from ._common import get_coordinator
from .tts_surrogate import _serialize_speaker

_LIMITS = {
    "record_seconds": 28,
    "max_audio_bytes": MAX_SOURCE_BYTES,
    "max_message_length": 1000,
    "max_targets": 10,
}
_TARGETS = vol.All([str], vol.Length(min=1, max=10))
_MAX_BASE64 = 4 * ((MAX_SOURCE_BYTES + 2) // 3)


async def _error(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
    error: HomeAssistantError,
) -> None:
    connection.send_error(
        msg["id"],
        "voice_error",
        await async_error_message(hass, error),
        translation_domain=error.translation_domain or DOMAIN,
        translation_key=error.translation_key or "voice_unavailable",
        translation_placeholders=error.translation_placeholders,
    )


@websocket_api.websocket_command({vol.Required("type"): "sberhome/voice/status"})
@websocket_api.async_response
async def ws_voice_status(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    coord = get_coordinator(hass)
    homes = []
    if coord is not None:
        cache = coord.state_cache
        devices = cache.get_all_devices()
        for home in cache.get_homes():
            speakers = []
            for uid, device in devices.items():
                if (
                    cache.device_home_id(uid) != home.id
                    or resolve_device_category(device) != SBER_SPEAKER_CATEGORY
                ):
                    continue
                speaker = _serialize_speaker(device, uid, coord)
                speaker["available"] = bool(
                    coord.audio is not None
                    and coord.audio.backend is not None
                    and device.serial_number
                    and speaker["online"] is not False
                )
                speakers.append(speaker)
            homes.append({"home_id": home.id, "name": home.name or "", "speakers": speakers})
    engines, default = tts_engines(hass) if coord is not None else ([], None)
    connection.send_result(
        msg["id"],
        {
            "loaded": coord is not None,
            "homes": homes,
            "tts_engines": engines,
            "default_tts_engine": default,
            "limits": dict(_LIMITS),
        },
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/voice/send_text",
        vol.Required("home_id"): str,
        vol.Required("device_ids"): _TARGETS,
        vol.Required("message"): vol.All(str, vol.Length(min=1, max=4000)),
        vol.Optional("tts_entity_id"): str,
        vol.Optional("language"): str,
        vol.Optional("tts_options"): dict,
    }
)
@websocket_api.async_response
async def ws_voice_send_text(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    try:
        coord = get_coordinator(hass)
        if coord is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="voice_unavailable")
        result = await coord.voice_service.async_send_text(
            msg["device_ids"],
            msg["message"],
            home_id=msg["home_id"],
            tts_entity_id=msg.get("tts_entity_id"),
            language=msg.get("language"),
            tts_options=msg.get("tts_options"),
        )
    except HomeAssistantError as error:
        await _error(hass, connection, msg, error)
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/voice/send_audio",
        vol.Required("home_id"): str,
        vol.Required("device_ids"): _TARGETS,
        vol.Required("audio_base64"): vol.All(str, vol.Length(min=1, max=_MAX_BASE64)),
        vol.Optional("mime_type"): vol.All(str, vol.Length(max=100)),
    }
)
@websocket_api.async_response
async def ws_voice_send_audio(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    try:
        coord = get_coordinator(hass)
        if coord is None:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="voice_unavailable")
        encoded = msg["audio_base64"]
        if not isinstance(encoded, str) or not 0 < len(encoded) <= _MAX_BASE64:
            raise ValueError
        try:
            data = base64.b64decode(encoded, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError from None
        if not data or len(data) > MAX_SOURCE_BYTES:
            raise ValueError
        result = await coord.voice_service.async_send_audio(
            msg["device_ids"], data, home_id=msg["home_id"]
        )
    except ValueError:
        await _error(
            hass,
            connection,
            msg,
            ServiceValidationError(
                translation_domain=DOMAIN, translation_key="voice_invalid_audio"
            ),
        )
        return
    except HomeAssistantError as error:
        await _error(hass, connection, msg, error)
        return
    connection.send_result(msg["id"], result)
