"""Panel controls for the shared, opt-in Home Assistant audio output."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError

from ..audio.manager import AudioError
from ..const import DOMAIN
from ..runtime.action_errors import async_error_message
from ._common import get_coordinator

if TYPE_CHECKING:
    from ..audio.manager import SpeakerAudioManager


def _get_manager(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> SpeakerAudioManager | None:
    """Use the coordinator's owner; never create a second audio runtime."""
    coord = get_coordinator(hass)
    manager = coord.audio if coord is not None else None
    if manager is None:
        connection.send_error(msg["id"], "not_loaded", "Audio output is not loaded")
    return manager


async def _async_send_audio_error(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
    error: AudioError,
) -> None:
    """Translate only the owner's safe error code, never a remote exception."""
    message = await async_error_message(
        hass, ServiceValidationError(translation_domain=DOMAIN, translation_key=error.code)
    )
    connection.send_error(msg["id"], error.code, message)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/audio/status",
        vol.Optional("serial"): vol.All(str, vol.Length(min=1)),
    }
)
@callback
def ws_audio_status(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Return the in-memory snapshot without discovery or audio network I/O."""
    if (manager := _get_manager(hass, connection, msg)) is not None:
        connection.send_result(msg["id"], manager.status(msg.get("serial")))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/audio/configure",
        vol.Required("serial"): vol.All(str, vol.Length(min=1)),
        vol.Required("enabled"): bool,
    }
)
@websocket_api.async_response
async def ws_audio_configure(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Apply an explicit enable/disable, protected by the package admin gate."""
    if (manager := _get_manager(hass, connection, msg)) is None:
        return
    try:
        await manager.async_configure(msg["serial"], msg["enabled"])
    except AudioError as error:
        await _async_send_audio_error(hass, connection, msg, error)
        return
    except Exception:  # noqa: BLE001 — no remote details enter WS responses or logs
        await _async_send_audio_error(hass, connection, msg, AudioError("audio_playback_failed"))
        return
    connection.send_result(msg["id"], manager.status())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/audio/test",
        vol.Required("serial"): vol.All(str, vol.Length(min=1)),
    }
)
@websocket_api.async_response
async def ws_audio_test(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Play a test only after an explicit admin request."""
    if (manager := _get_manager(hass, connection, msg)) is None:
        return
    try:
        await manager.async_test(msg["serial"])
    except AudioError as error:
        await _async_send_audio_error(hass, connection, msg, error)
        return
    except Exception:  # noqa: BLE001 — no remote details enter WS responses or logs
        await _async_send_audio_error(hass, connection, msg, AudioError("audio_playback_failed"))
        return
    connection.send_result(msg["id"], {"success": True})
