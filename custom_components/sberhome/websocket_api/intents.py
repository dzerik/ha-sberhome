"""Voice intents WS endpoints — поверх `intents.IntentService`.

Все endpoints возвращают serialized IntentSpec (`spec.to_dict()`) или
ошибки. UI отвечает за форму, обращается через `hass.callWS({type: ...})`.

Endpoints:
- `sberhome/intents/list` — список всех Sber-сценариев как IntentSpec'ов
- `sberhome/intents/get` — один по id
- `sberhome/intents/create` — POST /scenario/v2/scenario
- `sberhome/intents/update` — PUT /scenario/v2/scenario/{id}
- `sberhome/intents/delete` — DELETE
- `sberhome/intents/preview` — локальное сравнение состояний и фильтров слушателей
- `sberhome/intents/control` — подтверждённая команда исполнения или автозапуска
- `sberhome/intents/test` — устаревшая команда реального запуска, требует confirmed
- `sberhome/intents/schema` — registry schema для динамической формы
- `sberhome/intents/devices_for_picker` — устройства для UI device-picker'а,
  фильтр по category, БЕЗ HA enabled_device_ids фильтра
"""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from salute_client.exceptions import ApiError
from salute_mapper.gateway_entities import resolve_device_category

from ..const import DOMAIN
from ..intents import (
    IntentService,
    IntentSpec,
    schema_dict,
)
from ..intents.preview import preview_intent
from ..intents.service import IntentHistory
from ..runtime.action_errors import async_error_message, async_translate_cloud_errors
from ._common import get_coordinator


def _service(hass: HomeAssistant) -> IntentService | None:
    coord = get_coordinator(hass)
    return IntentService(coord) if coord is not None else None


# ---------------------------------------------------------------------------
# list / get / schema (read-only)
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/intents/list",
        vol.Optional("include_history", default=False): bool,
    }
)
@websocket_api.async_response
async def ws_list_intents(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    service = _service(hass)
    if service is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    try:
        history = IntentHistory() if msg.get("include_history") else None
        specs = await service.list_intents(history)
    except Exception as err:
        connection.send_error(msg["id"], "fetch_failed", str(err))
        return
    result: dict[str, Any] = {"intents": [_panel_spec(s) for s in specs]}
    if history is not None:
        result.update(history=history.rows, history_unavailable=history.unavailable)
    connection.send_result(msg["id"], result)


def _panel_spec(spec: IntentSpec) -> dict[str, Any]:
    """Only expose extras which the editor needs to round-trip, never cloud metadata."""
    return {
        **spec.to_dict(),
        "raw_extras": {
            **{k: spec.raw_extras[k] for k in ("timezone", "image") if k in spec.raw_extras},
            **({"_source_id": spec.id} if spec.id else {}),
        },
        "faulty": bool(spec.raw_extras.get("is_faulty")),
    }


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/intents/get",
        vol.Required("intent_id"): str,
    }
)
@websocket_api.async_response
async def ws_get_intent(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    service = _service(hass)
    if service is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    intent_id = msg["intent_id"]
    try:
        spec = await service.get_intent(intent_id)
    except Exception as err:
        connection.send_error(msg["id"], "fetch_failed", str(err))
        return
    if spec is None:
        connection.send_error(msg["id"], "not_found", f"Intent {intent_id} not found")
        return
    connection.send_result(msg["id"], _panel_spec(spec))


@websocket_api.websocket_command({vol.Required("type"): "sberhome/intents/schema"})
@websocket_api.async_response
async def ws_intent_schema(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Возвращает action-types schema для UI динамического render'а формы.

    Не требует coordinator (read-only схема), но проверяем для consistency.
    """
    if get_coordinator(hass) is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    connection.send_result(msg["id"], {"action_types": schema_dict()})


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


_INTENT_SPEC_SCHEMA = vol.Schema(
    {
        vol.Optional("id"): vol.Any(str, None),
        vol.Required("name"): vol.All(str, vol.Length(min=1, max=128)),
        vol.Required("phrases"): [str],
        vol.Optional("triggers", default=[]): [dict],
        vol.Required("actions"): [dict],
        vol.Optional("enabled", default=True): bool,
        vol.Optional("description", default=""): str,
        vol.Optional("raw_extras", default={}): dict,
    },
    extra=vol.ALLOW_EXTRA,  # будем игнорить лишние поля от UI без падения
)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/intents/create",
        vol.Required("spec"): _INTENT_SPEC_SCHEMA,
    }
)
@websocket_api.async_response
async def ws_create_intent(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    service = _service(hass)
    if service is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    spec = IntentSpec.from_dict(msg["spec"])
    try:
        result = await service.create_intent(spec)
    except Exception as err:
        connection.send_error(msg["id"], "create_failed", await async_error_message(hass, err))
        return
    connection.send_result(msg["id"], result.to_dict())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/intents/update",
        vol.Required("intent_id"): str,
        vol.Required("spec"): _INTENT_SPEC_SCHEMA,
    }
)
@websocket_api.async_response
async def ws_update_intent(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    service = _service(hass)
    if service is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    spec = IntentSpec.from_dict(msg["spec"])
    try:
        spec.raw_extras.setdefault("_source_id", msg["intent_id"])
        result = await service.update_intent(msg["intent_id"], spec)
    except Exception as err:
        connection.send_error(msg["id"], "update_failed", await async_error_message(hass, err))
        return
    connection.send_result(msg["id"], result.to_dict())


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/intents/delete",
        vol.Required("intent_id"): str,
    }
)
@websocket_api.async_response
async def ws_delete_intent(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    service = _service(hass)
    if service is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    try:
        await service.delete_intent(msg["intent_id"])
    except Exception as err:
        connection.send_error(msg["id"], "delete_failed", str(err))
        return
    connection.send_result(msg["id"], {"success": True})


# An open tab from an older release can still show the misleading "test event" label.
# Reject its unconfirmed command before any cloud request.
_CONFIRMED = vol.All(bool, vol.Equal(True))
_SCENARIO_ID = vol.All(str, vol.Match(r"^[A-Za-z0-9_-]{1,128}\Z"))


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/intents/preview",
        vol.Required("spec"): {
            vol.Required("id"): _SCENARIO_ID,
            vol.Required("name"): str,
            vol.Required("home_id"): vol.Any(str, None),
            vol.Required("phrases"): [str],
            vol.Required("triggers"): [dict],
        },
    }
)
@callback
def ws_preview_intent(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """The displayed snapshot is current even just after a save, before the next poll."""
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    try:
        spec = IntentSpec.from_dict(msg["spec"])
        result = preview_intent(spec, coord.devices, coord.listener_registry)
    except (AttributeError, TypeError, ValueError):
        connection.send_error(msg["id"], "invalid_format", "Invalid scenario conditions")
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/intents/control",
        vol.Required("intent_id"): _SCENARIO_ID,
        vol.Required("home_id"): vol.Any(str, None),
        vol.Required("operation"): vol.In(("run", "stop", "cancel", "enable", "disable")),
        vol.Required("confirmed"): _CONFIRMED,
    }
)
@websocket_api.async_response
async def ws_control_intent(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Check current identity and availability before sending exactly one control."""
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    scenario_id, op = msg["intent_id"], msg["operation"]
    try:
        async with async_translate_cloud_errors(coord, refresh_scenarios=True):
            current = await coord.client.scenarios.get(scenario_id)
            if (
                current.id != scenario_id
                or (current.home_id or None) != msg["home_id"]
                or (current.is_faulty and op in ("run", "enable"))
                or (op == "cancel" and current.is_active is False)
            ):
                connection.send_error(msg["id"], "unavailable", "Scenario unavailable")
                return
            if op == "run":
                await coord.async_execute_scenario(scenario_id)
            elif op == "stop":
                await coord.async_stop_scenario(scenario_id)
            elif op == "cancel":
                try:
                    await coord.async_cancel_scenario(scenario_id)
                except ApiError as err:
                    if err.status_code != 409:
                        raise
                    raise ServiceValidationError(
                        translation_domain=DOMAIN, translation_key="scenario_cancel_not_allowed"
                    ) from err
            else:
                await coord.async_set_scenario_active(scenario_id, op == "enable")
    except Exception as err:
        connection.send_error(msg["id"], "control_failed", await async_error_message(hass, err))
        return
    connection.send_result(msg["id"], {"success": True})


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/intents/test",
        vol.Required("intent_id"): _SCENARIO_ID,
        vol.Required("confirmed"): _CONFIRMED,
    }
)
@websocket_api.async_response
async def ws_test_intent(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Совместимость со старыми клиентами после подтверждения реального запуска."""
    service = _service(hass)
    if service is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return
    try:
        result = await service.test_intent(msg["intent_id"])
    except Exception as err:
        connection.send_error(msg["id"], "test_failed", str(err))
        return
    connection.send_result(msg["id"], {"success": True, "sber_response": result})


# ---------------------------------------------------------------------------
# Device picker — extensible filter
# ---------------------------------------------------------------------------


@websocket_api.websocket_command(
    {
        vol.Required("type"): "sberhome/intents/devices_for_picker",
        vol.Optional("category"): vol.Any(str, [str]),
    }
)
def ws_devices_for_picker(
    hass: HomeAssistant,
    connection: websocket_api.ActiveConnection,
    msg: dict[str, Any],
) -> None:
    """Список устройств для UI device-picker'а в форме action data.

    КЛЮЧЕВОЕ ОТЛИЧИЕ от обычного `sberhome/get_devices`: возвращает ВСЕ
    Sber-устройства независимо от HA `enabled_device_ids`. Пользователь
    может выбрать колонку для TTS-action'а даже если она не подключена
    в HA — Sber-сценарий выполнится в облаке без участия HA.

    Args:
        category: optional фильтр. str или list[str], сопоставляется через
            `resolve_category(image_set_type)`. Например `"sber_speaker"`
            для TTS-pick'а.
    """
    coord = get_coordinator(hass)
    if coord is None:
        connection.send_error(msg["id"], "not_loaded", "Integration not loaded")
        return

    category_filter: set[str] | None = None
    if "category" in msg:
        raw = msg["category"]
        if isinstance(raw, str):
            category_filter = {raw}
        elif isinstance(raw, list):
            category_filter = {str(c) for c in raw if c}

    out: list[dict[str, Any]] = []
    for device_id, dto in coord.state_cache.get_all_devices().items():
        cat = resolve_device_category(dto)
        if category_filter is not None and cat not in category_filter:
            continue
        out.append(
            {
                "device_id": device_id,
                "name": dto.display_name or device_id,
                "category": cat,
                "image_set_type": dto.image_set_type,
                "model": dto.device_info.model if dto.device_info else None,
                "room": coord.state_cache.device_room(device_id),
            }
        )
    # Стабильная сортировка по имени для UI.
    out.sort(key=lambda d: (d["category"] or "", d["name"] or ""))
    connection.send_result(msg["id"], {"devices": out})


__all__ = [
    "ws_create_intent",
    "ws_delete_intent",
    "ws_devices_for_picker",
    "ws_get_intent",
    "ws_intent_schema",
    "ws_list_intents",
    "ws_test_intent",
    "ws_update_intent",
]
