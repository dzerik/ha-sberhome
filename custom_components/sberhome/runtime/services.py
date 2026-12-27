"""Register SberHome services once and resolve the target entry for each call."""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, cast

import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_CONFIG_ENTRY_ID
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service

from ..const import DOMAIN, LOGGER, NO_SPEAKERS_IN_HOME
from .action_errors import async_translate_cloud_errors, refresh_failure
from .yaml_config import async_reload_yaml

if TYPE_CHECKING:
    from homeassistant.core import ServiceResponse
    from homeassistant.util.json import JsonArrayType, JsonObjectType

    from ..coordinator import SberHomeConfigEntry

RAW_DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")
"""Формат device_id для `send_raw_command`: он подставляется в путь запроса.

Идентификаторы Сбера — hex/UUID-подобные строки; `/`, `.`, `?`, `%` и
пробелы запрещены, чтобы запрос не ушёл на другой путь облака.
"""

RAW_STATE_MAX_ITEMS = 64
"""Максимум атрибутов в одном `desired_state` сырой команды."""

RAW_STATE_MAX_BYTES = 16 * 1024
"""Максимальный размер `desired_state` сырой команды в JSON (байт)."""


def _validate_raw_state(value: Any) -> list[dict[str, Any]]:
    """Проверить `desired_state` для `sberhome.send_raw_command`.

    Принимает список объектов AttributeValueDto или ту же структуру строкой
    JSON (удобно вставлять из журнала). Типы значений внутри атрибутов не
    проверяются — сервис отладочный и должен уметь отправить и заведомо
    неверное значение, — но форма запроса и его размер ограничены.

    Args:
        value: Значение поля `state` из вызова сервиса.

    Returns:
        Список атрибутов, готовый к отправке.

    Raises:
        vol.Invalid: Не JSON, не список объектов с непустым строковым `key`,
            пустой список, больше `RAW_STATE_MAX_ITEMS` атрибутов или больше
            `RAW_STATE_MAX_BYTES` байт.
    """
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError as err:
            raise vol.Invalid("state is not valid JSON") from err
    if not isinstance(value, list) or not value:
        raise vol.Invalid("state must be a non-empty list of attribute objects")
    if len(value) > RAW_STATE_MAX_ITEMS:
        raise vol.Invalid(f"state has more than {RAW_STATE_MAX_ITEMS} attributes")
    for item in value:
        if not isinstance(item, dict):
            raise vol.Invalid("every state item must be an object")
        key = item.get("key")
        if not isinstance(key, str) or not key:
            raise vol.Invalid("every state item needs a non-empty string 'key'")
    try:
        encoded = json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as err:
        raise vol.Invalid("state is not JSON-serializable") from err
    if len(encoded.encode("utf-8")) > RAW_STATE_MAX_BYTES:
        raise vol.Invalid(f"state is larger than {RAW_STATE_MAX_BYTES} bytes")
    return value


CONFIG_ENTRY_FIELD: dict[vol.Marker, Any] = {vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string}
"""Необязательное поле сервисов: запись SberHome, к которой адресован вызов."""

SERVICE_ENTRY_SCHEMA = vol.Schema(CONFIG_ENTRY_FIELD)
"""Схема сервисов без собственных полей (`refresh`, `reload_intents`)."""

SEND_RAW_COMMAND_SCHEMA = vol.Schema(
    {
        **CONFIG_ENTRY_FIELD,
        vol.Required("device_id"): vol.All(str, vol.Match(RAW_DEVICE_ID_RE)),
        vol.Required("state"): _validate_raw_state,
    }
)
"""Схема `sberhome.send_raw_command`: безопасный device_id и ограниченный payload."""

SURROGATE_SEND_SCHEMA = vol.Schema(
    {
        **CONFIG_ENTRY_FIELD,
        vol.Required("message"): str,
        vol.Optional("device_ids"): [str],
    }
)
"""Схема `sberhome.tts_send` и `sberhome.ttc_send`."""

VOICE_SEND_SCHEMA = vol.Schema(
    {
        **CONFIG_ENTRY_FIELD,
        vol.Required("message"): vol.All(str, vol.Length(min=1, max=4000)),
        vol.Required("device_ids"): vol.All([str], vol.Length(min=1, max=10)),
        vol.Optional("tts_entity_id"): str,
        vol.Optional("language"): str,
        vol.Optional("tts_options"): dict,
    }
)


@callback
def _async_get_service_entry(hass: HomeAssistant, call: ServiceCall) -> SberHomeConfigEntry:
    """Найти загруженную запись SberHome, к которой адресован вызов сервиса.

    Без `config_entry_id` берётся та же запись, с которой работает панель:
    первая загруженная (`websocket_api._common.get_config_entry`). Манифест
    объявляет `single_config_entry`, так что обычно она единственная.

    Args:
        hass: Экземпляр Home Assistant.
        call: Вызов сервиса; поле `config_entry_id` необязательно.

    Returns:
        Загруженная запись с координатором в `runtime_data`.

    Raises:
        ServiceValidationError: Записи с указанным id нет (или она чужого
            домена), SberHome не настроен вовсе или запись не загружена.
    """
    entry_id: str | None = call.data.get(ATTR_CONFIG_ENTRY_ID)
    if entry_id is not None:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="config_entry_not_found",
                translation_placeholders={"config_entry_id": entry_id},
            )
    else:
        loaded = hass.config_entries.async_loaded_entries(DOMAIN)
        if loaded:
            return cast("SberHomeConfigEntry", loaded[0])
        entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
        if not entries:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="no_config_entry"
            )
        entry = entries[0]
    if entry.state is not ConfigEntryState.LOADED:
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="config_entry_not_loaded",
            translation_placeholders={"title": entry.title},
        )
    return cast("SberHomeConfigEntry", entry)


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Регистрация сервисов интеграции (из `async_setup`, один раз на hass).

    Каждый сервис принимает необязательный `config_entry_id` и работает с
    одной записью (см. `_async_get_service_entry`). Ошибки — исключения
    с переводом (`strings.json` → `exceptions`): `ServiceValidationError`
    для неверного вызова, неизвестной или незагруженной записи,
    `HomeAssistantError` для сбоев облака. При успехе сервисы возвращают
    данные ответа, как и раньше (с `"ok": true`).

    Права доступа:

    - `send_raw_command` и `reload_intents` — только для администраторов
      (`async_register_admin_service`). Первый шлёт в облако произвольное
      состояние любого устройства аккаунта в обход сущностей, второй читает
      `configuration.yaml` и создаёт/меняет облачные сценарии Сбера.
    - `refresh`, `tts_send`, `ttc_send` — для всех пользователей. `refresh`
      ничего не меняет, а только опрашивает облако (аналог
      `homeassistant.update_entity`). `tts_send`/`ttc_send` делают то же, что
      notify-сущности «Sber TTS/TTC», которые любой пользователь HA и так
      может вызвать через `notify.send_message`; закрытие только сервиса
      защиты не добавило бы.

    Debug service `sberhome.send_raw_command`:

    Позволяет из Developer Tools → Services отправить произвольный
    `desired_state` list в Sber API — для экспериментов с serialized format
    (напр. выяснить реальный диапазон saturation/brightness для конкретной
    лампы).

    Возвращает response: sent payload + device_id, так что видно что
    именно ушло. Реальный HTTP-response от Sber логируется на DEBUG
    уровне.
    """

    async def _send_raw(call: ServiceCall) -> ServiceResponse:
        from datetime import UTC, datetime

        entry = _async_get_service_entry(hass, call)
        coord = entry.runtime_data
        device_id: str = call.data["device_id"]
        state: JsonArrayType = call.data["state"]

        # Debug service: пишем raw через transport — без AttributeValueDto
        # парсинга, чтобы пользователь мог отправить даже некорректные
        # payloads и увидеть как gateway отреагирует.
        timestamp = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        try:
            async with async_translate_cloud_errors(coord):
                await coord.client.transport.put(
                    f"/devices/{device_id}/state",
                    json={
                        "device_id": device_id,
                        "desired_state": state,
                        "timestamp": timestamp,
                    },
                )
        except HomeAssistantError:
            LOGGER.warning("send_raw_command to %s failed (payload=%s)", device_id, state)
            raise

        LOGGER.info("send_raw_command to %s: %s", device_id, state)
        return {"ok": True, "device_id": device_id, "state": state}

    async_register_admin_service(
        hass,
        DOMAIN,
        "send_raw_command",
        _send_raw,
        schema=SEND_RAW_COMMAND_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _refresh(call: ServiceCall) -> ServiceResponse:
        """Принудительно обновить state записи из Sber Gateway.

        Полезно когда WS push молчит или лаг / нужно гарантированно свежее
        значение перед автоматизацией. Возвращает число обновлённых entry.

        Опрос идёт через ``async_refresh``, а не debounced
        ``async_request_refresh``: автоматизация ждёт результат именно этого
        вызова, и сбой опроса должен остановить её, а не пропасть в журнале.

        Raises:
            HomeAssistantError: Опрос устройств или настроек колонок не удался.
        """
        coord = _async_get_service_entry(hass, call).runtime_data
        coord.reset_background_polls()
        await coord.async_refresh()
        if not coord.last_update_success:
            raise refresh_failure(coord) from coord.last_exception
        # Форсируем и настройки колонок (/v18) — они на отдельном опросе,
        # обычный refresh их не тянет. Так action «Обновить» подтягивает
        # правки, сделанные в приложении Сбера. False при недоступном домене
        # (SMS-вход, облако отказало этому входу в доступе — домен отключается)
        # — не сбой; сбой — когда домен после попытки по-прежнему доступен.
        if not await coord.async_refresh_staros() and coord.has_staros_settings():
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="speaker_settings_refresh_failed",
            )
        return {"ok": True, "refreshed_entries": 1}

    hass.services.async_register(
        DOMAIN,
        "refresh",
        _refresh,
        schema=SERVICE_ENTRY_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _reload_intents(call: ServiceCall) -> ServiceResponse:
        """Перечитать `configuration.yaml:sberhome.intents` + reconcile.

        Не требует рестарта HA — удобно после правки YAML.
        Возвращает отчёт ReconcileReport.to_dict() под entry_id записи.
        Additive: orphan'ы только логируются, не удаляются.

        Raises:
            ServiceValidationError: Запись не найдена или не загружена,
                YAML не разбирается или не проходит схему.
            HomeAssistantError: `configuration.yaml` не читается или часть
                intent'ов не применилась в облаке.
        """
        return await async_reload_yaml(hass, _async_get_service_entry(hass, call))

    async_register_admin_service(
        hass,
        DOMAIN,
        "reload_intents",
        _reload_intents,
        schema=SERVICE_ENTRY_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _surrogate_send(call: ServiceCall, service_attr: str, label: str) -> ServiceResponse:
        """Общий обработчик tts_send / ttc_send.

        Обход строгой схемы `notify.send_message` (HA 2023.7+): валидатор не
        пропускает `device_ids` внутри `data`, поэтому выбрать конкретную
        колонку через notify нельзя. Здесь `device_ids` — обычный параметр
        сервиса, а интеграция сама зовёт `<coord>.<service_attr>.send`
        (edit-then-run surrogate-сценария).

        Роутинг: указанные `device_ids` группируются по дому-владельцу через
        `state_cache.device_home_id` — команда уходит ТОЛЬКО в тот дом, которому
        принадлежит колонка; чужие для данного кэша UUID (`device_home_id is
        None`) отсекаются. Без `device_ids` — broadcast: все дома записи, все
        колонки (`send` с None).

        Отправка идёт во все найденные дома; если хоть в одном она не удалась,
        после обхода поднимается первая ошибка.

        Raises:
            ServiceValidationError: Запись не найдена или не загружена, ни одна
                колонка не найдена (дома без колонок при broadcast пропускаются),
                шаблон текста не рендерится.
            HomeAssistantError: Облако не приняло команду хотя бы для одного дома.
        """
        entry = _async_get_service_entry(hass, call)
        coord = entry.runtime_data
        message: str = call.data["message"]
        device_ids: list[str] | None = call.data.get("device_ids")
        svc = getattr(coord, service_attr)
        cache = coord.state_cache

        targets: list[tuple[str, list[str] | None]]
        if device_ids:
            by_home: dict[str, list[str]] = {}
            for did in device_ids:
                home_id = cache.device_home_id(did)
                if home_id:
                    by_home.setdefault(home_id, []).append(did)
            targets = list(by_home.items())
        else:
            targets = [(home.id, None) for home in cache.get_homes() if home.id]

        results: JsonObjectType = {}
        errors: list[HomeAssistantError] = []
        for home_id, ids in targets:
            try:
                async with async_translate_cloud_errors(coord):
                    await svc.send(home_id, message, ids)
            except HomeAssistantError as err:
                if ids is None and err.translation_key == NO_SPEAKERS_IN_HOME:
                    # Broadcast: дом без колонок (дача, офис) просто пропускаем.
                    continue
                LOGGER.warning("%s to home %s failed: %r", label, home_id, err)
                errors.append(err)
            else:
                results[home_id] = "ok"

        if errors:
            raise errors[0]
        if not results:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="speakers_not_found"
            )
        return {"ok": True, "results": results}

    async def _tts_send(call: ServiceCall) -> ServiceResponse:
        """Озвучить `message` (TTS) на колонках Sber. См. _surrogate_send."""
        return await _surrogate_send(call, "tts_service", "tts_send")

    async def _ttc_send(call: ServiceCall) -> ServiceResponse:
        """Выполнить ассистент-команду `message` (TTC) на колонках Sber."""
        return await _surrogate_send(call, "ttc_service", "ttc_send")

    for _svc_name, _svc_handler in (("tts_send", _tts_send), ("ttc_send", _ttc_send)):
        hass.services.async_register(
            DOMAIN,
            _svc_name,
            _svc_handler,
            schema=SURROGATE_SEND_SCHEMA,
            supports_response=SupportsResponse.OPTIONAL,
        )

    async def _voice_send(call: ServiceCall) -> dict[str, Any]:
        coord = _async_get_service_entry(hass, call).runtime_data
        return await coord.voice_service.async_send_text(
            call.data["device_ids"],
            call.data["message"],
            tts_entity_id=call.data.get("tts_entity_id"),
            language=call.data.get("language"),
            tts_options=call.data.get("tts_options"),
        )

    hass.services.async_register(
        DOMAIN,
        "voice_send",
        _voice_send,
        schema=VOICE_SEND_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
