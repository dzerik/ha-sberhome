"""The SberHome integration."""

from __future__ import annotations

from uuid import uuid4

import httpx
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
)
from salute_client.home.api import StarosSettingsAPI
from salute_client.home.auth import (
    AuthManager,
    AuthManagerProtocol,
    CsafrontAuthManager,
    CsafrontTokens,
    SberIdBearerAuth,
    SberIdTokens,
)
from salute_client.home.const import (
    AUTH_METHOD_CSAFRONT,
    AUTH_METHOD_SBERID,
    COMPANION_BASE_URL,
    STAROS_SETTINGS_USER_AGENT,
)
from salute_client.home.transport import HttpTransport

from .adapters.attr_labels import async_load_attr_labels
from .audio.manager import CONF_AUDIO_OUTPUT, CONF_AUDIO_SOURCE_ID, SpeakerAudioManager
from .auth.token_store import (
    CONF_COMPANION_TOKENS,
    CONF_CSAFRONT_TOKENS,
    HACsafrontTokenStore,
    HATokenStore,
)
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
    entry_data_key,
)
from .coordinator import SberHomeConfigEntry, SberHomeCoordinator
from .devices.selection_migration import async_migrate_selection
from .devices.unique_id_repair import async_repair_rotated_unique_ids
from .monitoring.conflict import ISSUE_ID as CONFLICT_ISSUE_ID
from .monitoring.conflict import async_update_conflict_issue
from .monitoring.sberstack_notice import async_watch_sberstack_ui
from .monitoring.single_entry import async_setup_multiple_entries_issue
from .repairs import async_update_repair_issues
from .runtime.api import REQUEST_TIMEOUT, SberAPI, async_init_ssl
from .runtime.services import async_register_services
from .runtime.yaml_config import CONFIG_SCHEMA as CONFIG_SCHEMA
from .runtime.yaml_config import (
    async_apply_yaml_listeners,
    async_load_yaml,
    async_reconcile_yaml_intents,
)
from .settings import only_live_settings_changed
from .websocket_api import async_setup_websocket_api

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


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """YAML-секция `sberhome:` — парсим и кэшируем для reconcile.

    Вызывается HA до setup_entry. Если в `configuration.yaml` есть
    блок `sberhome.intents:`, парсим его в `IntentSpec`-ы и сохраняем
    в `hass.data` для последующей применения через reconcile_intents().

    Парсинг — fail-soft: ошибка в YAML логируется, но не блокирует
    setup интеграции (config_entry-flow всё ещё работает).
    """
    async_load_yaml(hass, config)

    # Сервисы регистрируются здесь, а не при настройке записи: так они видны
    # и проверяются, даже когда запись не загружена, а вызов в этот момент
    # получает понятную ошибку, а не «сервис не найден».
    async_register_services(hass)

    # Вторую запись добавить уже нельзя (single_config_entry), но созданные
    # до этого остаются — замечание в Repairs говорит, какой из них управляет
    # панель. Подписка до настройки записей, живёт вместе с hass.
    async_setup_multiple_entries_issue(hass)
    async_watch_sberstack_ui(hass, DOMAIN)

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
    transport = HttpTransport(http=http, auth=auth, owns_http=False)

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
            owns_http=False,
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
        from salute_client.cast import SberCastBackend

        cast_transport = HttpTransport(
            http=http,
            owns_http=False,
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
    # WS API регистрируется однократно, даже если облако пока недоступно.
    # Подписи атрибутов для WS-форм читаются с диска заранее и в executor'е:
    # сам WS-обработчик работает в event loop, где файловый I/O запрещён.
    await async_load_attr_labels(hass)
    async_setup_websocket_api(hass)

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

    # Reload на смену options из WS (enabled_device_ids).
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
    await async_reconcile_yaml_intents(hass, coordinator)

    # YAML-driven listeners — резолв filter.home (по имени) → home_id
    # выполняется после первого refresh, когда state_cache знает дома.
    async_apply_yaml_listeners(hass, coordinator)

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


async def _async_entry_updated(hass: HomeAssistant, entry: SberHomeConfigEntry) -> None:
    """React on options change only. data-only updates (token rotation) ignored.

    `OptionsFlowWithReload` не покрывает смену options через WS API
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
    формат SDK `token["obtained_at"]`. Раньше конвертация делалась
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
      форвардим, ждём выбора устройств в параметрах HA.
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

    if unloaded and not hass.config_entries.async_loaded_entries(DOMAIN):
        # Последняя запись ушла — снимаем repair issue о конфликте.
        from homeassistant.helpers import issue_registry as ir

        ir.async_delete_issue(hass, DOMAIN, CONFLICT_ISSUE_ID)

    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: SberHomeConfigEntry) -> None:
    """Clean up when a config entry is removed."""
    from .auth.state import pending_auth_flows

    pending_auth_flows.pop(entry.entry_id, None)
