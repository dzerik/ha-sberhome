"""The SberHome integration."""

from __future__ import annotations

import contextlib
import json
import pathlib
import re
from typing import Any, cast
from uuid import uuid4

import httpx
import voluptuous as vol
from homeassistant.components.frontend import (
    async_register_built_in_panel,
    async_remove_panel,
)
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import ATTR_CONFIG_ENTRY_ID, Platform
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.loader import async_get_integration

from ._ha_token_store import (
    CONF_COMPANION_TOKENS,
    CONF_CSAFRONT_TOKENS,
    HACsafrontTokenStore,
    HATokenStore,
)
from .action_errors import async_translate_cloud_errors, refresh_failure
from .aiosber.api import StarosSettingsAPI
from .aiosber.auth import (
    AuthManager,
    AuthManagerProtocol,
    CsafrontAuthManager,
    CsafrontTokens,
    SberIdBearerAuth,
    SberIdTokens,
)
from .aiosber.const import (
    AUTH_METHOD_CSAFRONT,
    AUTH_METHOD_SBERID,
    COMPANION_BASE_URL,
    STAROS_SETTINGS_USER_AGENT,
)
from .aiosber.transport import HttpTransport
from .api import REQUEST_TIMEOUT, SberAPI, async_init_ssl
from .attr_labels import async_load_attr_labels
from .audio import CONF_AUDIO_OUTPUT, CONF_AUDIO_SOURCE_ID, SpeakerAudioManager
from .conflict import ISSUE_ID as CONFLICT_ISSUE_ID
from .conflict import async_update_conflict_issue
from .const import (
    CONF_AUTH_METHOD,
    CONF_ENABLED_DEVICE_IDS,
    CONF_ENABLED_DEVICE_UIDS,
    CONF_TOKEN,
    DOMAIN,
    ENTRY_DATA_KINDS,
    ENTRY_DATA_OPTIONS,
    ENTRY_DATA_PLATFORMS_FORWARDED,
    LOGGER,
    NO_SPEAKERS_IN_HOME,
    entry_data_key,
)
from .coordinator import SberHomeConfigEntry, SberHomeCoordinator
from .intents.reconciler import reconcile_intents
from .intents.service import IntentService
from .intents.yaml_loader import INTENTS_SCHEMA, load_intents_from_config
from .listeners import LISTENERS_SCHEMA, load_listeners_from_config
from .repairs import async_update_repair_issues
from .selection_migration import async_migrate_selection
from .settings import only_live_settings_changed
from .single_entry import async_setup_multiple_entries_issue
from .unique_id_repair import async_repair_rotated_unique_ids
from .websocket_api import async_setup_websocket_api

# YAML-config для voice intents — опциональная декларативная альтернатива
# UI-вкладке «Voice Intents». См. intents/yaml_loader.py для shape.
CONF_INTENTS = "intents"
# YAML-config для read-only listeners (Sber scenario events → HA events).
# См. listeners/yaml_loader.py для shape.
CONF_LISTENERS = "listeners"

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Optional(CONF_INTENTS, default=[]): INTENTS_SCHEMA,
                vol.Optional(CONF_LISTENERS, default=[]): LISTENERS_SCHEMA,
            }
        ),
    },
    extra=vol.ALLOW_EXTRA,
)

# Ключ в hass.data для хранения распарсенных YAML intent'ов между
# `async_setup()` (где config доступен) и `async_setup_entry()` /
# service reload (где доступа к config-arg нет).
_HASS_DATA_YAML_INTENTS = f"{DOMAIN}_yaml_intents"
# Аналогичный ключ для listeners — раздаётся между async_setup и
# async_setup_entry где coordinator + state_cache уже готовы для резолва
# `filter.home` (по имени) → home_id (UUID).
_HASS_DATA_YAML_LISTENERS = f"{DOMAIN}_yaml_listeners"

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.EVENT,
    Platform.FAN,
    Platform.HUMIDIFIER,
    Platform.LIGHT,
    Platform.MEDIA_PLAYER,
    Platform.NOTIFY,
    Platform.NUMBER,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
    Platform.VACUUM,
]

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


CONFIG_ENTRY_FIELD = {vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string}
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

_PANEL_URL_PATH = "sberhome"
_PANEL_STATIC_PATH = "/sberhome_panel"


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """YAML-секция `sberhome:` — парсим и кэшируем для reconcile.

    Вызывается HA до setup_entry. Если в `configuration.yaml` есть
    блок `sberhome.intents:`, парсим его в `IntentSpec`-ы и сохраняем
    в `hass.data` для последующей применения через reconcile_intents().

    Парсинг — fail-soft: ошибка в YAML логируется, но не блокирует
    setup интеграции (config_entry-flow всё ещё работает).
    """
    domain_config = config.get(DOMAIN) or {}
    raw_intents = domain_config.get(CONF_INTENTS) or []
    intent_specs: list = []
    if raw_intents:
        try:
            intent_specs = load_intents_from_config(raw_intents)
        except (vol.Invalid, ValueError) as err:
            LOGGER.error(
                "Ошибка в configuration.yaml sberhome.intents: %s. "
                "YAML-intents игнорируются до исправления.",
                err,
            )
            intent_specs = []
        else:
            LOGGER.info(
                "YAML sberhome.intents: загружено %d intent(s) — будут "
                "синхронизированы с Sber после первого refresh.",
                len(intent_specs),
            )
    hass.data[_HASS_DATA_YAML_INTENTS] = intent_specs

    # Listeners: парсим в том же async_setup. Slugs intents считаем
    # «зарезервированными» — listener с тем же slug автоматически
    # будет отключён (см. listeners.yaml_loader).
    raw_listeners = domain_config.get(CONF_LISTENERS) or []
    listener_specs: list = []
    if raw_listeners:
        reserved_slugs = {
            s.raw_extras.get("yaml_slug") for s in intent_specs if s.raw_extras.get("yaml_slug")
        }
        try:
            listener_specs = load_listeners_from_config(
                raw_listeners, reserved_slugs=reserved_slugs
            )
        except (vol.Invalid, ValueError) as err:
            LOGGER.error(
                "Ошибка в configuration.yaml sberhome.listeners: %s. "
                "YAML-listeners игнорируются до исправления.",
                err,
            )
            listener_specs = []
        else:
            LOGGER.info(
                "YAML sberhome.listeners: загружено %d listener(s) — "
                "будут активированы после первого refresh (home_id резолв).",
                len(listener_specs),
            )
    hass.data[_HASS_DATA_YAML_LISTENERS] = listener_specs

    # Сервисы регистрируются здесь, а не при настройке записи: так они видны
    # и проверяются, даже когда запись не загружена, а вызов в этот момент
    # получает понятную ошибку, а не «сервис не найден».
    _async_register_services(hass)

    # Вторую запись добавить уже нельзя (single_config_entry), но созданные
    # до этого остаются — замечание в Repairs говорит, какой из них управляет
    # панель. Подписка до настройки записей, живёт вместе с hass.
    async_setup_multiple_entries_issue(hass)

    return True


async def async_setup_entry(hass: HomeAssistant, entry: SberHomeConfigEntry) -> bool:
    """Set up SberHome from a config entry.

    Первый refresh выполняется через `async_config_entry_first_refresh` —
    платформы форвардятся только после того, как `coordinator.devices`
    заполнен, иначе `async_forward_entry_setups` создавал бы 0 entities.

    При ошибках refresh (auth/network/rate-limit) coordinator маппит их в
    `ConfigEntryAuthFailed` / `UpdateFailed`. HA-фреймворк из `UpdateFailed`
    первого refresh сам делает `ConfigEntryNotReady` и планирует retry.

    Настройка безопасна к исключениям: при ЛЮБОЙ ошибке после создания
    httpx-клиента (`ConfigEntryNotReady`, `ConfigEntryAuthFailed`, отмена
    задачи, неожиданное исключение) клиент закрывается, WebSocket и фоновые
    задачи останавливаются, записи в `hass.data` удаляются — и только потом
    исключение пробрасывается дальше. Иначе каждая повторная попытка
    настройки при недоступном облаке оставляла бы висящий пул соединений.
    """
    # Shared SSL + один httpx.AsyncClient на entry (используется SberAPI и
    # HttpTransport через DI). Без этого раньше создавались два независимых
    # httpx клиента с отдельными connection pool'ами и дубль SSL ручки.
    ssl_ctx = await async_init_ssl(hass)
    http = httpx.AsyncClient(verify=ssl_ctx, timeout=REQUEST_TIMEOUT)
    try:
        coordinator = _create_coordinator(hass, entry, http)
    except BaseException:
        # Координатора ещё нет — закрыть клиент больше некому.
        await http.aclose()
        raise

    try:
        await _async_start_entry(hass, entry, coordinator)
    except BaseException:
        await _async_abort_setup(hass, entry, coordinator)
        raise
    return True


def _create_coordinator(
    hass: HomeAssistant, entry: SberHomeConfigEntry, http: httpx.AsyncClient
) -> SberHomeCoordinator:
    """Собрать auth-менеджеры, транспорты и координатор поверх общего клиента.

    Args:
        hass: Экземпляр Home Assistant.
        entry: Настраиваемая запись.
        http: Общий httpx-клиент записи; владение переходит координатору.

    Returns:
        Координатор, который закроет ``http`` в ``async_shutdown``.

    Raises:
        ConfigEntryAuthFailed: У выбранного способа входа нет сохранённых токенов.
    """
    # SberAPI инстанс нужен для config_flow PKCE-обновления (reauth) и
    # для legacy SberID flow. Для CSAFront flow SberID-токенов нет —
    # передаём пустой dict.
    auth_method = entry.data.get(CONF_AUTH_METHOD, AUTH_METHOD_SBERID)
    sber_token = entry.data.get(CONF_TOKEN)
    if auth_method == AUTH_METHOD_SBERID and not sber_token:
        raise ConfigEntryAuthFailed("Sber ID tokens missing — reauth required")
    sber_token = sber_token or {"access_token": ""}
    sber = SberAPI(token=sber_token, http=http)

    # Диспатч на нужный auth manager по auth_method (default — legacy SberID).
    auth: AuthManagerProtocol
    if auth_method == AUTH_METHOD_CSAFRONT:
        csaf_store = HACsafrontTokenStore(hass, entry)
        csaf_data = entry.data.get("csafront_tokens")
        if not csaf_data:
            raise ConfigEntryAuthFailed("CSAFront tokens missing — reauth required")
        initial = CsafrontTokens.from_dict(csaf_data)
        auth = CsafrontAuthManager(
            http=http,
            store=csaf_store,
            initial=initial,
            on_tokens_refreshed=csaf_store.save_refreshed,
        )
    else:
        store = HATokenStore(hass, entry)
        # Ротированные SberID токены персистятся в entry.data, чтобы выживать
        # рестарт HA: refresh_token у Sber одноразовый, и без save_sberid
        # после первой ротации токен в entry.data становится невалиден.
        auth = AuthManager(
            http=http,
            store=store,
            sberid_tokens=sber.sberid_tokens,
            on_sberid_refreshed=store.save_sberid,
        )
    transport = HttpTransport(http=http, auth=auth)

    # Канал настроек умных колонок Сбера (companion-хост, Authorization: Bearer).
    # Каналу нужен СЫРОЙ SberID access_token (клиент b1f0f0c6), а не обменянный
    # на нём companion smart_home-токен (его отдаёт AuthManager для gateway).
    #
    # SberID-вход: канал делит SberID-токен с ОСНОВНЫМ `auth` через
    # `auth.sberid_bearer()`. Единый владелец ротации одноразового
    # refresh_token — раньше здесь поднимался отдельный SberIdBearerAuth на том
    # же `token`, и два независимых refresh'а гонялись: тот, что обновлялся
    # вторым (обычно этот канал), ловил invalid_grant, домен настроек гас
    # (`_staros_api=None`), и панель ошибочно показывала «вход по SMS —
    # переавторизуйтесь». Общий authority эту гонку убирает.
    #
    # SMS-вход (CSAFront): основной токен сюда не подходит; если при входе
    # получен ОТДЕЛЬНЫЙ SberID-набор `companion_settings_tokens` — поднимаем
    # для него свой SberIdBearerAuth (отдельный токен, гонки нет).
    settings_auth: AuthManagerProtocol | None = None
    if auth_method == AUTH_METHOD_SBERID:
        # duck-typing вместо isinstance: `auth` типизирован протоколом, а
        # `sberid_bearer` есть только у AuthManager (SberID-вход).
        bearer_factory = getattr(auth, "sberid_bearer", None)
        if sber_token.get("access_token") and callable(bearer_factory):
            settings_auth = bearer_factory()
    else:
        bundle = entry.data.get("companion_settings_tokens")
        if bundle and bundle.get("access_token"):
            settings_store = HATokenStore(hass, entry, sberid_key="companion_settings_tokens")
            settings_auth = SberIdBearerAuth(
                http,
                SberIdTokens.from_dict(bundle),
                on_refreshed=settings_store.save_sberid,
            )

    staros_settings_api: StarosSettingsAPI | None = None
    if settings_auth is not None:
        settings_transport = HttpTransport(
            http=http,
            auth=settings_auth,
            base_url=COMPANION_BASE_URL,
            user_agent=STAROS_SETTINGS_USER_AGENT,
            auth_header_name="Authorization",
            auth_header_prefix="Bearer ",
        )
        staros_settings_api = StarosSettingsAPI(settings_transport)

    # Shared http закрывает coordinator.async_shutdown() — один раз (aclose у
    # sber при DI no-op, transport клиентом не владеет).
    coordinator = SberHomeCoordinator(
        hass,
        entry,
        sber,
        transport,
        auth,
        staros_settings_api=staros_settings_api,
        shared_http=http,
    )
    source_id = entry.data.get(CONF_AUDIO_SOURCE_ID) or f"sberhome-audio_{uuid4()}"
    backend = None
    if settings_auth is not None:
        from .aiosber.sbercast import SberCastBackend

        cast_transport = HttpTransport(
            http=http,
            auth=settings_auth,
            base_url="https://staros-api-md.devices.sberbank.ru",
            auth_header_name="Authorization",
            auth_header_prefix="Bearer ",
        )
        backend = SberCastBackend(cast_transport, source_id)
    coordinator.audio = SpeakerAudioManager(
        hass,
        entry,
        coordinator,
        backend=backend,
        source_id=source_id,
        http=http,
    )
    return coordinator


async def _async_start_entry(
    hass: HomeAssistant, entry: SberHomeConfigEntry, coordinator: SberHomeCoordinator
) -> None:
    """Первый опрос, платформы, сервисы и YAML-настройки записи.

    Args:
        hass: Экземпляр Home Assistant.
        entry: Настраиваемая запись.
        coordinator: Созданный для записи координатор.

    Raises:
        ConfigEntryAuthFailed: Облако отвергло токены — HA запустит reauth.
        ConfigEntryNotReady: Облако недоступно — HA повторит настройку.
    """
    # Panel + WS API не зависят от devices — регистрируем до refresh,
    # чтобы при ConfigEntryNotReady (retry) панель и WS не перерегистрировались.
    # Подписи атрибутов для WS-форм читаются с диска заранее и в executor'е:
    # сам WS-обработчик работает в event loop, где файловый I/O запрещён.
    await async_load_attr_labels(hass)
    async_setup_websocket_api(hass)
    await _async_register_panel(hass)

    # Ошибки опроса координатор сам переводит в ConfigEntryAuthFailed /
    # UpdateFailed, а HA превращает UpdateFailed первого опроса в
    # ConfigEntryNotReady и повторяет настройку.
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = coordinator
    if coordinator.audio is not None:
        entry.async_on_unload(
            coordinator.async_add_listener(coordinator.audio.async_handle_coordinator_update)
        )
        coordinator.audio.async_handle_coordinator_update()
    entry.async_on_unload(coordinator.async_start_command_sweep())
    coordinator.on_health_changed = lambda: async_update_repair_issues(hass, coordinator)
    async_update_repair_issues(hass, coordinator)

    # Выбор устройств переводится на стабильный ключ здесь, а не в
    # `async_migrate_entry`: там нет ни сети, ни кэша, и сопоставить облачный id
    # с серийником не из чего. Обе операции идут до форварда платформ, чтобы
    # сущности сразу поднялись с правильными идентификаторами.
    coordinator.selection_migration_pending = not await async_migrate_selection(
        hass, entry, coordinator
    )
    await async_repair_rotated_unique_ids(hass, entry, coordinator)

    # Уборка легаси-сущностей at_home: раньше был один глобальный
    # switch/binary_sensor (`sberhome_at_home_switch`/`_sensor`); с 5.24.2
    # они per-home. Старые unique_id больше не создаются — убираем
    # осиротевшие записи реестра, чтобы не висели «unavailable».
    from homeassistant.helpers import entity_registry as er

    _ent_reg = er.async_get(hass)
    for _platform, _uid in (
        ("switch", "sberhome_at_home_switch"),
        ("binary_sensor", "sberhome_at_home_sensor"),
    ):
        _legacy_id = _ent_reg.async_get_entity_id(_platform, DOMAIN, _uid)
        if _legacy_id is not None:
            _ent_reg.async_remove(_legacy_id)

    # Платформы форвардятся ТОЛЬКО если пользователь явно выбрал устройства
    # в панели. Новые установки стартуют с пустым enabled_device_ids → 0
    # entities в HA до выбора. Legacy установки (без ключа options) считаются
    # backward-compat passthrough — все устройства импортируются как раньше.
    forwarded = _should_forward_platforms(entry)
    # Запоминаем факт форварда на случай reload'а: unload должен снимать
    # платформы только если они были подняты (иначе `async_unload_platforms`
    # бросает "Config entry was never loaded!"). На reload после
    # первого toggle enabled это и происходило — options уже изменились,
    # так что `_should_forward_platforms(entry)` возвращал True, хотя в
    # предыдущем setup платформы были пустыми и не форвардились.
    # Флаг ставится ДО форварда: если форвард прервётся на полпути, откат
    # настройки должен знать, что платформы могли успеть подняться.
    hass.data[entry_data_key(ENTRY_DATA_PLATFORMS_FORWARDED, entry.entry_id)] = forwarded
    if forwarded:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Reload на смену options из panel WS (enabled_device_ids).
    # Снэпшотим options, чтобы отличать update_entry(data=…) от
    # update_entry(options=…) — первое бывает часто (token rotation в
    # HATokenStore), и reload-каждый-раз привёл бы к перезапуску каждые
    # 24 часа без надобности.
    hass.data[entry_data_key(ENTRY_DATA_OPTIONS, entry.entry_id)] = dict(entry.options)
    entry.async_on_unload(entry.add_update_listener(_async_entry_updated))

    # YAML-driven intents reconcile — best-effort, не блокирует setup
    # при ошибке. Применяется после первого успешного refresh, чтобы
    # state_cache.get_homes() уже знал все дома (нужен intent service
    # для populate last_fired_at).
    await _async_reconcile_yaml_intents(hass, coordinator)

    # YAML-driven listeners — резолв filter.home (по имени) → home_id
    # выполняется после первого refresh, когда state_cache знает дома.
    _async_apply_yaml_listeners(hass, coordinator)

    # Детектор конфликта с альтернативными Sber-интеграциями (issue #10).
    async_update_conflict_issue(hass)


async def _async_abort_setup(
    hass: HomeAssistant, entry: SberHomeConfigEntry, coordinator: SberHomeCoordinator
) -> None:
    """Откатить прерванную настройку: освободить всё, что успело появиться.

    Вызывается из `async_setup_entry` перед тем, как исключение уйдёт в HA.
    Сбой самой уборки только логируется — он не должен подменить исходную
    ошибку, по которой HA решает, повторять ли настройку или просить reauth.
    Обратные вызовы из `entry.async_on_unload` (таймер команд, update
    listener) HA снимает сам после неудачной настройки.

    Args:
        hass: Экземпляр Home Assistant.
        entry: Запись, настройка которой прервалась.
        coordinator: Координатор записи; его ``async_shutdown`` идемпотентен.
    """
    if hass.data.get(entry_data_key(ENTRY_DATA_PLATFORMS_FORWARDED, entry.entry_id)):
        try:
            await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
        except Exception:  # noqa: BLE001 — часть платформ могла не подняться
            LOGGER.debug("Откат настройки: платформы выгружены не полностью", exc_info=True)
    try:
        await coordinator.async_shutdown()
    except Exception:  # noqa: BLE001 — не подменяем исходную ошибку настройки
        LOGGER.warning("Откат настройки: координатор остановлен с ошибкой", exc_info=True)
    _async_remove_entry_data(hass, entry)


@callback
def _async_remove_entry_data(hass: HomeAssistant, entry: SberHomeConfigEntry) -> None:
    """Удалить из `hass.data` всё, что хранилось под ``entry_id`` записи.

    Общие для интеграции маркеры (панель, WS-команды, сервисы, YAML) не
    трогаются — они живут, пока загружена хоть одна запись или сам HA.
    """
    for kind in ENTRY_DATA_KINDS:
        hass.data.pop(entry_data_key(kind, entry.entry_id), None)


async def _async_reconcile_yaml_intents(
    hass: HomeAssistant, coordinator: SberHomeCoordinator
) -> None:
    """Применить кэшированные в hass.data YAML-intents к Sber.

    Best-effort: ошибка не блокирует setup интеграции. Подробный отчёт
    о create/update/orphan/failed уходит в LOGGER.info / warning.
    """
    yaml_specs = hass.data.get(_HASS_DATA_YAML_INTENTS) or []
    if not yaml_specs:
        return
    try:
        service = IntentService(coordinator)
        homes = coordinator.state_cache.get_homes()
        report = await reconcile_intents(service, yaml_specs, homes=homes)
        LOGGER.info("YAML intents reconciled: %s", report.summary_line())
    except Exception:
        LOGGER.exception(
            "YAML intents reconcile failed — продолжаем без них. "
            "После исправления вызовите service `sberhome.reload_intents`."
        )


def _async_apply_yaml_listeners(hass: HomeAssistant, coordinator: SberHomeCoordinator) -> None:
    """Подключить YAML-listeners к coordinator.listener_registry.

    Резолв filter.home: если в YAML был ``home`` (имя), ищем UUID
    среди реальных домов из state_cache. Если не нашли — listener
    отключается (enabled=False) с warning в лог. Если в YAML был
    ``home_id`` и он уже UUID реального дома — пропускаем как есть.

    Идемпотентно: ``listener_registry.replace(...)`` полностью
    заменяет содержимое реестра.
    """
    from dataclasses import replace

    yaml_listeners = hass.data.get(_HASS_DATA_YAML_LISTENERS) or []
    if not yaml_listeners:
        # Явно очищаем registry — могло остаться от прошлого reload'а.
        coordinator.listener_registry.replace([])
        return

    homes = coordinator.state_cache.get_homes()
    homes_by_id = {h.id for h in homes}
    homes_by_name = {h.name.strip().casefold(): h.id for h in homes if h.name}

    resolved_specs = []
    for spec in yaml_listeners:
        raw_home = spec.filter.home_id
        if raw_home is None:
            resolved_specs.append(spec)
            continue
        if raw_home in homes_by_id:
            # Уже UUID реального дома — оставляем как есть.
            resolved_specs.append(spec)
            continue
        resolved_home_id = homes_by_name.get(raw_home.strip().casefold())
        if resolved_home_id is None:
            LOGGER.warning(
                "Listener %r filter.home=%r не найден среди реальных домов — disabled",
                spec.name,
                raw_home,
            )
            resolved_specs.append(replace(spec, enabled=False))
            continue
        new_filter = replace(spec.filter, home_id=resolved_home_id)
        new_spec = replace(spec, filter=new_filter)
        resolved_specs.append(new_spec)

    coordinator.listener_registry.replace(resolved_specs)
    LOGGER.info(
        "YAML listeners применены: %d (enabled=%d) к coordinator.listener_registry",
        len(resolved_specs),
        sum(1 for s in resolved_specs if s.enabled),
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
            return cast(SberHomeConfigEntry, loaded[0])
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
    return cast(SberHomeConfigEntry, entry)


def _async_register_services(hass: HomeAssistant) -> None:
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

    async def _send_raw(call: ServiceCall) -> dict[str, object]:
        from datetime import UTC, datetime

        entry = _async_get_service_entry(hass, call)
        coord = entry.runtime_data
        device_id: str = call.data["device_id"]
        state: list[dict[str, Any]] = call.data["state"]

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

    async def _refresh(call: ServiceCall) -> dict[str, object]:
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

    async def _reload_intents(call: ServiceCall) -> dict[str, object]:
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
        from homeassistant.config import load_yaml_config_file

        entry = _async_get_service_entry(hass, call)
        coord = entry.runtime_data

        try:
            # HA helper: возвращает уже распарсенный configuration.yaml.
            yaml_path = hass.config.path("configuration.yaml")
            yaml_config = await hass.async_add_executor_job(load_yaml_config_file, yaml_path)
        except OSError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="yaml_unavailable",
                translation_placeholders={"error": str(err)},
            ) from err
        except HomeAssistantError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="yaml_invalid",
                translation_placeholders={"error": str(err)},
            ) from err

        try:
            validated = CONFIG_SCHEMA({DOMAIN: yaml_config.get(DOMAIN) or {}})
            specs = load_intents_from_config(validated[DOMAIN].get(CONF_INTENTS) or [])
        except (vol.Invalid, ValueError) as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="yaml_invalid",
                translation_placeholders={"error": str(err)},
            ) from err

        hass.data[_HASS_DATA_YAML_INTENTS] = specs

        # Listeners (v5.5.0+) перечитываем в той же service-команде.
        # Cross-collection slug collision: intents reserved первыми.
        raw_listeners = validated[DOMAIN].get(CONF_LISTENERS) or []
        try:
            reserved_slugs = {
                s.raw_extras.get("yaml_slug") for s in specs if s.raw_extras.get("yaml_slug")
            }
            listener_specs = load_listeners_from_config(
                raw_listeners, reserved_slugs=reserved_slugs
            )
        except (vol.Invalid, ValueError) as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="yaml_invalid",
                translation_placeholders={"error": f"listeners: {err}"},
            ) from err
        hass.data[_HASS_DATA_YAML_LISTENERS] = listener_specs

        report = await reconcile_intents(
            IntentService(coord), specs, homes=coord.state_cache.get_homes()
        )
        # Listeners применяются отдельно от reconcile — home_id резолв
        # из state_cache + replace в coordinator.listener_registry.
        _async_apply_yaml_listeners(hass, coord)

        LOGGER.info(
            "Service sberhome.reload_intents: %d intent(s) + %d listener(s), %s",
            len(specs),
            len(listener_specs),
            report.summary_line(),
        )
        if report.failed:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="intents_reconcile_failed",
                translation_placeholders={
                    "count": str(len(report.failed)),
                    "intents": ", ".join(slug for slug, _reason in report.failed),
                },
            )
        return {
            "ok": True,
            "intents_count": len(specs),
            "listeners_count": len(listener_specs),
            "results": {entry.entry_id: report.to_dict()},
        }

    async_register_admin_service(
        hass,
        DOMAIN,
        "reload_intents",
        _reload_intents,
        schema=SERVICE_ENTRY_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )

    async def _surrogate_send(
        call: ServiceCall, service_attr: str, label: str
    ) -> dict[str, object]:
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

        results: dict[str, object] = {}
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

    async def _tts_send(call: ServiceCall) -> dict[str, object]:
        """Озвучить `message` (TTS) на колонках Sber. См. _surrogate_send."""
        return await _surrogate_send(call, "tts_service", "tts_send")

    async def _ttc_send(call: ServiceCall) -> dict[str, object]:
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


async def _async_entry_updated(hass: HomeAssistant, entry: SberHomeConfigEntry) -> None:
    """React on options change only. data-only updates (token rotation) ignored.

    `OptionsFlowWithReload` не покрывает смену options через panel WS API
    (`coordinator.async_set_enabled_device_ids`), поэтому слушаем update_entry
    вручную. HA не даёт прямого сравнения "что именно изменилось", так что
    сохраняем snapshot в hass.data и сравниваем.
    """
    key = entry_data_key(ENTRY_DATA_OPTIONS, entry.entry_id)
    prev = hass.data.get(key)
    if prev is None:
        # Снимка нет только пока запись выгружается или перезагружается: unload
        # его удаляет, а новая настройка сама прочитает актуальные options.
        # Reload отсюда был бы вторым подряд.
        return
    current = dict(entry.options)
    if prev == current:
        return  # только data поменялось (токены) — не reloadим
    hass.data[key] = current
    previous_without_audio = {k: v for k, v in prev.items() if k != CONF_AUDIO_OUTPUT}
    current_without_audio = {k: v for k, v in current.items() if k != CONF_AUDIO_OUTPUT}
    if previous_without_audio == current_without_audio:
        if entry.runtime_data.audio is not None:
            await entry.runtime_data.audio.async_apply_options()
        return
    if only_live_settings_changed(prev, current):
        # Интервал опроса, буферы DevTools, таймаут команд — без перезагрузки:
        # перезапуск рвёт WebSocket и заново строит все сущности ради мелочи.
        entry.runtime_data.apply_settings(current)
        return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_migrate_entry(hass: HomeAssistant, entry: SberHomeConfigEntry) -> bool:
    """Миграция config entry между ConfigFlow VERSION.

    v1 → v2: legacy authlib-стиль `token["expires_at"]` конвертим в
    aiosber-стиль `token["obtained_at"]`. Раньше конвертация делалась
    на каждом чтении токена через `api._normalize_legacy_token` — это
    убирается после миграции, чтобы не тянуть compat-слой вечно.

    Downgrade guard: если entry.version > нашего handler'а, возвращаем
    False — HA покажет пользователю "Migration failed" вместо silent
    breakage. Это защищает от ситуации "HACS случайно откатил код на
    старую версию, а entry уже мигрирован в новую".
    """
    if entry.version > 3:
        LOGGER.error(
            "Cannot downgrade SberHome config entry from v%d to v3. "
            "Install a newer integration version or remove/re-add the entry.",
            entry.version,
        )
        return False

    if entry.version < 2:
        LOGGER.info(
            "Migrating SberHome config entry from v%d to v2",
            entry.version,
        )
        new_data = dict(entry.data)
        token = dict(new_data.get(CONF_TOKEN) or {})
        if "obtained_at" not in token and "expires_at" in token:
            expires_in = int(token.get("expires_in", 3600))
            token["obtained_at"] = token["expires_at"] - expires_in
            token.pop("expires_at", None)
            new_data[CONF_TOKEN] = token
        hass.config_entries.async_update_entry(entry, data=new_data, version=2)
        LOGGER.info("Migration to v2 complete")

    if entry.version < 3:
        # Вычистить следы ДРУГОГО метода авторизации. При переезде SMS↔SberID
        # (delete+re-add, либо старые версии интеграции) в entry.data оставались
        # токены прежнего метода: приватные данные (телефон SMS-входа) и мёртвые
        # одноразовые refresh_token'ы в .storage. Runtime читает только ключи
        # своего auth_method, но хранить чужое незачем.
        new_data = dict(entry.data)
        method = new_data.get(CONF_AUTH_METHOD, AUTH_METHOD_SBERID)
        if method == AUTH_METHOD_SBERID:
            # gateway+настройки на `token`(+companion_tokens); SMS-ключи — мусор.
            foreign_keys = (CONF_CSAFRONT_TOKENS, "companion_settings_tokens")
        else:
            # csafront: gateway на csafront_tokens, настройки — на
            # companion_settings_tokens; SberID `token`/companion_tokens — мусор.
            foreign_keys = (CONF_TOKEN, CONF_COMPANION_TOKENS)
        removed = [k for k in foreign_keys if new_data.pop(k, None) is not None]
        # Телефон из SMS-входа мог осесть в заголовке SberID-записи.
        new_title = entry.title
        if method == AUTH_METHOD_SBERID and entry.title and "SMS" in entry.title:
            new_title = "SberHome"
        if removed or new_title != entry.title:
            LOGGER.info(
                "Migrating to v3: удалены следы чужого auth-метода (%s)",
                ", ".join(removed) or "title",
            )
            hass.config_entries.async_update_entry(entry, data=new_data, title=new_title, version=3)
        else:
            hass.config_entries.async_update_entry(entry, version=3)
        LOGGER.info("Migration to v3 complete")
    return True


def _should_forward_platforms(entry: SberHomeConfigEntry) -> bool:
    """Решить, надо ли форвардить platforms на основе opt-in выбора.

    - `enabled_device_ids` отсутствует в options → legacy install,
      passthrough (форвардим всегда).
    - `enabled_device_ids` пустой → opt-in новый install, ничего не
      форвардим, ждём выбора в панели.
    - `enabled_device_ids` непустой → форвардим, платформы создадут
      entities только для выбранных (фильтр в `coordinator._filter_enabled`).
    """
    enabled = entry.options.get(CONF_ENABLED_DEVICE_UIDS)
    if enabled is None:
        enabled = entry.options.get(CONF_ENABLED_DEVICE_IDS)
    if enabled is None:
        return True
    # Решение принимается по ДЛИНЕ сохранённого списка, а не по числу
    # сопоставленных устройств: при недоступном облаке сопоставленных ноль, и
    # завязка на них означала бы, что у пользователя разом исчезают все
    # сущности при первом же сетевом сбое.
    return len(enabled) > 0


async def async_unload_entry(hass: HomeAssistant, entry: SberHomeConfigEntry) -> bool:
    """Unload a config entry.

    Координатор останавливается здесь явно, до выгрузки остального: закрыть
    httpx-клиент и остановить WS task нужно раньше, чем HA обойдёт
    обратные вызовы `entry.async_on_unload` (там повторный вызов
    `async_shutdown` — no-op). После успешной выгрузки в `hass.data` не
    остаётся ничего, что хранилось под ``entry_id`` записи.
    """
    # ВАЖНО: проверяем по snapshot факта форварда, а не по текущим
    # options — иначе после первого toggle enabled на реальной установке
    # (options изменились → `_should_forward_platforms` = True, но при
    # прошлом setup платформы не форвардились → `async_unload_platforms`
    # бросает "Config entry was never loaded!").
    was_forwarded = hass.data.get(entry_data_key(ENTRY_DATA_PLATFORMS_FORWARDED, entry.entry_id))
    if was_forwarded is None:
        # Fallback для legacy setup'ов без флага (не должно срабатывать
        # после 3.8.1, но на всякий).
        was_forwarded = _should_forward_platforms(entry)
    if was_forwarded:
        unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    else:
        unloaded = True

    if unloaded:
        coordinator = entry.runtime_data
        if coordinator is not None:
            await coordinator.async_shutdown()
        _async_remove_entry_data(hass, entry)

    # Если последняя SberHome-запись уходит — снимаем panel и очищаем
    # marker в hass.data, иначе повторное добавление integration не
    # зарегистрирует panel снова (ранний return в _async_register_panel).
    if unloaded and not hass.config_entries.async_loaded_entries(DOMAIN):
        with contextlib.suppress(KeyError, ValueError):
            async_remove_panel(hass, _PANEL_URL_PATH)
        hass.data.pop(f"{DOMAIN}_panel_registered", None)
        # Последняя запись ушла — снимаем repair issue о конфликте.
        from homeassistant.helpers import issue_registry as ir

        ir.async_delete_issue(hass, DOMAIN, CONFLICT_ISSUE_ID)

    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: SberHomeConfigEntry) -> None:
    """Clean up when a config entry is removed."""
    from .auth_state import pending_auth_flows

    pending_auth_flows.pop(entry.entry_id, None)


async def _async_register_panel(hass: HomeAssistant) -> None:
    """Register frontend panel + static path (idempotent)."""
    marker = f"{DOMAIN}_panel_registered"
    if hass.data.get(marker):
        return

    panel_dir = str(pathlib.Path(__file__).parent / "www")
    await hass.http.async_register_static_paths(
        [StaticPathConfig(_PANEL_STATIC_PATH, panel_dir, cache_headers=False)]
    )

    # Version читается из manifest.json через HA loader, чтобы cache-buster
    # panel JS менялся одновременно с версией интеграции (без дубля
    # константы в const.py, которая регулярно отставала от manifest).
    integration = await async_get_integration(hass, DOMAIN)
    version = integration.version or "0"

    async_register_built_in_panel(
        hass,
        component_name="custom",
        sidebar_title="SberHome",
        sidebar_icon="mdi:home-assistant",
        frontend_url_path=_PANEL_URL_PATH,
        config={
            "_panel_custom": {
                "name": "sberhome-panel",
                "module_url": f"{_PANEL_STATIC_PATH}/sberhome-panel.js?v={version}",
            }
        },
        require_admin=True,
    )
    hass.data[marker] = True
