"""WebSocket API package for SberHome panel (PR #12).

Provides real-time data to the frontend SPA panel via Home Assistant native
WebSocket commands. Split across domain modules:

- ``_common``  — shared `get_coordinator` / `get_config_entry` helpers.
- ``status``   — connection + polling stats, token expiry, WS connection.
- ``devices``  — list ALL Sber devices + per-device enabled flag, device detail.
- ``enabled``  — set/toggle enabled set (opt-in device picker).
- ``log``      — WS message ring buffer + subscribe.
- ``settings`` — get/update_settings, force refresh.
- ``state_diffs`` — per-device reported_state deltas (DevTools #1).
- ``diagnose``   — per-device diagnostic advisor (DevTools #2).
- ``replay``     — replay / inject WS messages (DevTools #3).
- ``commands``   — outbound command confirmation tracker (DevTools #4).
- ``validation`` — inbound payload schema validator (DevTools #5).
"""

from __future__ import annotations

import logging

from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback

from ..const import DOMAIN
from .audio import ws_audio_configure, ws_audio_status, ws_audio_test
from .catalog import ws_scenario_templates
from .commands import ws_clear_commands, ws_commands, ws_subscribe_commands
from .devices import (
    ws_device_detail,
    ws_device_write_schema,
    ws_get_devices,
    ws_refetch_device,
)
from .diagnose import ws_diagnose_device
from .enabled import ws_set_device_area, ws_set_enabled, ws_toggle_device
from .images import ws_device_image
from .intents import (
    ws_control_intent,
    ws_create_intent,
    ws_delete_intent,
    ws_devices_for_picker,
    ws_get_intent,
    ws_intent_schema,
    ws_list_intents,
    ws_preview_intent,
    ws_test_intent,
    ws_update_intent,
)
from .inventory import ws_bridge_inventory
from .listeners import ws_list_listeners
from .log import ws_clear_message_log, ws_message_log, ws_subscribe_messages
from .pairing import (
    ws_get_wifi_credentials,
    ws_list_matter_categories,
    ws_matter_attestation,
    ws_matter_complete,
    ws_matter_connect_controller,
    ws_matter_connect_device,
    ws_matter_noc,
    ws_start_pairing,
)
from .replay import ws_inject_ws_message, ws_replay_ws_message
from .rooms import (
    ws_get_groups,
    ws_get_homes,
    ws_get_rooms,
    ws_refresh_ota,
    ws_refresh_scenarios,
    ws_rename_room,
)
from .settings import (
    ws_export_config,
    ws_force_refresh,
    ws_get_settings,
    ws_import_config,
    ws_update_settings,
)
from .staros import ws_staros_dump, ws_staros_list, ws_staros_restore_equalizer
from .state_diffs import (
    ws_clear_state_diffs,
    ws_state_diffs,
    ws_subscribe_state_diffs,
)
from .status import ws_capabilities, ws_get_status
from .ttc_surrogate import (
    ws_ensure_ttc_surrogate,
    ws_status_ttc_surrogate,
    ws_test_ttc_surrogate,
)
from .tts_surrogate import (
    ws_ensure_tts_surrogate,
    ws_status_tts_surrogate,
    ws_test_tts_surrogate,
)
from .validation import (
    ws_clear_validation_issues,
    ws_subscribe_validation_issues,
    ws_validation_issues,
)
from .voice import ws_voice_send_audio, ws_voice_send_text, ws_voice_status

_LOGGER = logging.getLogger(__name__)

_COMMANDS = (
    ws_bridge_inventory,
    ws_voice_status,
    ws_voice_send_text,
    ws_voice_send_audio,
    ws_audio_status,
    ws_audio_configure,
    ws_audio_test,
    ws_capabilities,
    ws_device_image,
    ws_get_status,
    ws_get_devices,
    ws_device_detail,
    ws_refetch_device,
    ws_device_write_schema,
    ws_set_device_area,
    ws_set_enabled,
    ws_toggle_device,
    ws_message_log,
    ws_clear_message_log,
    ws_subscribe_messages,
    ws_get_rooms,
    ws_get_groups,
    ws_get_homes,
    ws_rename_room,
    ws_refresh_scenarios,
    ws_refresh_ota,
    ws_get_wifi_credentials,
    ws_list_matter_categories,
    ws_start_pairing,
    ws_matter_attestation,
    ws_matter_noc,
    ws_matter_complete,
    ws_matter_connect_controller,
    ws_matter_connect_device,
    ws_list_intents,
    ws_get_intent,
    ws_intent_schema,
    ws_create_intent,
    ws_update_intent,
    ws_delete_intent,
    ws_test_intent,
    ws_scenario_templates,
    ws_control_intent,
    ws_preview_intent,
    ws_devices_for_picker,
    # v5.5.0 — YAML-decl listeners (read-only)
    ws_list_listeners,
    ws_get_settings,
    ws_update_settings,
    ws_force_refresh,
    ws_export_config,
    ws_import_config,
    # DevTools #1 — state diffs (v3.10.0)
    ws_state_diffs,
    ws_clear_state_diffs,
    ws_subscribe_state_diffs,
    # DevTools #2 — per-device diagnose (v3.11.0)
    ws_diagnose_device,
    # DevTools #3 — replay / inject WS (v3.12.0)
    ws_inject_ws_message,
    ws_replay_ws_message,
    # DevTools #4 — command confirmation tracker (v3.13.0)
    ws_commands,
    ws_clear_commands,
    ws_subscribe_commands,
    # DevTools #5 — inbound schema validator (v3.14.0)
    ws_validation_issues,
    ws_clear_validation_issues,
    ws_subscribe_validation_issues,
    # v5.6.0 — TTS surrogate (status / ensure / test)
    ws_status_tts_surrogate,
    ws_ensure_tts_surrogate,
    ws_test_tts_surrogate,
    # v5.33.0 — TTC surrogate (команда ассистенту): status / ensure / test
    ws_status_ttc_surrogate,
    ws_ensure_ttc_surrogate,
    ws_test_ttc_surrogate,
    # v5.21.0 — настройки умных колонок (канал /v18): таб «Колонки»
    ws_staros_list,
    ws_staros_restore_equalizer,
    # v6.2.0 — сырой дамп дерева настроек колонки (диагностика/фикстуры)
    ws_staros_dump,
)


@callback
def async_setup_websocket_api(hass: HomeAssistant) -> None:
    """Idempotent registration of all SberHome panel WS commands.

    Every command is wrapped in :func:`websocket_api.require_admin` here,
    at the single registration point, so a command added to
    :data:`_COMMANDS` later is admin-only by construction.  The panel is
    administrative: its commands change the device selection and rooms,
    push raw messages through the handlers, reveal the temporary Wi-Fi
    password used for pairing and the whole cloud traffic log.
    """
    marker = f"{DOMAIN}_ws_registered"
    if hass.data.get(marker):
        return
    hass.data[marker] = True
    for command in _COMMANDS:
        websocket_api.async_register_command(hass, websocket_api.require_admin(command))
    _LOGGER.debug("SberHome WebSocket API registered (admin-only)")


__all__ = [
    "async_setup_websocket_api",
    "ws_clear_commands",
    "ws_clear_message_log",
    "ws_clear_state_diffs",
    "ws_clear_validation_issues",
    "ws_commands",
    "ws_device_detail",
    "ws_diagnose_device",
    "ws_ensure_tts_surrogate",
    "ws_export_config",
    "ws_force_refresh",
    "ws_bridge_inventory",
    "ws_get_devices",
    "ws_get_settings",
    "ws_capabilities",
    "ws_get_status",
    "ws_device_image",
    "ws_inject_ws_message",
    "ws_list_listeners",
    "ws_message_log",
    "ws_refetch_device",
    "ws_replay_ws_message",
    "ws_set_device_area",
    "ws_set_enabled",
    "ws_staros_list",
    "ws_staros_dump",
    "ws_state_diffs",
    "ws_status_tts_surrogate",
    "ws_subscribe_commands",
    "ws_subscribe_messages",
    "ws_subscribe_state_diffs",
    "ws_subscribe_validation_issues",
    "ws_test_tts_surrogate",
    "ws_toggle_device",
    "ws_import_config",
    "ws_update_settings",
    "ws_validation_issues",
]
