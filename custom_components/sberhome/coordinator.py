"""DataUpdateCoordinator for SberHome.

Поддерживает два режима получения обновлений:
- **Polling** (всегда) — periodic refresh через `_async_update_data()`.
- **WebSocket push** (если доступен) — `wss://ws.iot.sberdevices.ru` с
  диспетчеризацией DEVICE_STATE → patch локального state + `_async_apply_push_data`
  (без сдвига таймера опроса).

WS — additive: polling остаётся как fallback при разрыве соединения.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import dataclasses
import inspect
import math
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import httpx
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_OFF, STATE_ON, Platform
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)

from ._staros_redact import redact_staros_tree
from ._ws_adapter import make_aiohttp_factory
from .aiosber import SberClient, SocketMessageDto, StateCache, Topic, TopicRouter, WebSocketClient
from .aiosber.api import DeviceAPI, IndicatorAPI, InventoryAPI, ScenarioAPI, StarosSettingsAPI
from .aiosber.auth import AuthManagerProtocol
from .aiosber.const import STAROS_SETTINGS_POLL_INTERVAL_SEC
from .aiosber.dto import AttributeValueDto, IndicatorColor, IndicatorColors
from .aiosber.dto.device import DeviceDto
from .aiosber.dto.scenario import ScenarioDto
from .aiosber.dto.settings import StarosDeviceDto
from .aiosber.dto.union import UnionDto
from .aiosber.exceptions import ApiError as CoreApiError
from .aiosber.exceptions import AuthError as CoreAuthError
from .aiosber.exceptions import RateLimitError
from .aiosber.exceptions import SberError as CoreSberError
from .aiosber.service.stereo import Pair, index_pairs
from .aiosber.transport import HttpTransport
from .api import SberAPI, async_init_ssl
from .audio import SpeakerAudioManager
from .command_tracker import CommandTracker
from .const import (
    CONF_COMMAND_TIMEOUT,
    CONF_DEVTOOLS_BUFFER_SIZE,
    CONF_ENABLED_DEVICE_IDS,
    CONF_ENABLED_DEVICE_UIDS,
    CONF_SCAN_INTERVAL,
    CONF_SELECTION_MIRROR,
    CONF_SELECTION_SCHEMA,
    DOMAIN,
    ENTRY_DATA_OPTIONS,
    ENTRY_DATA_PRUNE_MISSES,
    LOGGER,
    SELECTION_SCHEMA_VERSION,
    WS_CONNECTED_SCAN_INTERVAL,
    entry_data_key,
)
from .identity import device_match_keys, resolve_enabled_ids, to_uids
from .intent_dispatcher import (
    EVENT_SBERHOME_INTENT,  # noqa: F401 — re-export (тесты/панель импортируют отсюда)
    IntentDispatcher,
)
from .listeners import ListenerRegistry
from .registry_maintenance import prune_stale_devices, remove_unlinked_devices
from .sbermap import (
    EQ_PRESET_MANUAL,
    HaEntityData,
    StarosSettingEntity,
    build_staros_value,
    build_synthetic_equalizer,
    equalizer_preset_bands,
    map_device_to_entities,
    map_settings_screen_to_entities,
    product_supports_equalizer,
)
from .schema_validator import ValidationCollector
from .settings import read_settings
from .state_diff import DiffCollector
from .ttc_surrogate import TtcSurrogateService
from .tts_surrogate import TtsSurrogateService
from .voice_commands import VoiceCommandService
from .ws_devtools import WsDevToolsRecorder

# Пауза между неуспешной командой и retry. 1 sec ловит большую часть
# transient network glitches gateway'я без раздражающего пользователя
# задержкой реакции.
COMMAND_RETRY_DELAY = 1.0

# Как часто закрываются команды, не подтверждённые за command_timeout.
# Раньше sweep шёл только на тике опроса, а при живом WS опрос раз в 600 с:
# молчаливый отказ облака показывался «pending» до десяти минут.
COMMAND_SWEEP_INTERVAL = timedelta(seconds=5)

# Направление строки лога для сообщения, которое сейчас инжектится из DevTools;
# None — настоящий трафик. ContextVar, а не атрибут: настоящий WS-push,
# обработанный параллельно в другой задаче, не должен получить метку replay.
_INJECT_DIRECTION: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "sberhome_inject_direction", default=None
)

# Пауза после ответа 429 без заголовка Retry-After: облако ограничило частоту,
# но не сказало, на сколько. Минута — не долбим облако штатным 30-секундным
# интервалом и не пропадаем надолго.
RATE_LIMIT_DEFAULT_BACKOFF_SEC = 60.0

# Верхняя граница паузы по Retry-After: ошибочный заголовок («через неделю»)
# не должен выключить опрос надолго.
RATE_LIMIT_MAX_BACKOFF_SEC = 3600.0

# Допуск на неточность планировщика HA: плановый опрос ставится на
# ``int(loop.time()) + доля_секунды + интервал``, то есть может сработать почти
# на секунду раньше конца паузы. Без допуска такой опрос считался бы «внутри
# паузы», и облако ждало бы лишний полный интервал.
RATE_LIMIT_SCHEDULE_SLACK_SEC = 1.0

# `UpdateFailed(retry_after=)` есть только в новых HA; на более старых пауза
# делается растягиванием `update_interval` до конца окна.
_UPDATE_FAILED_SUPPORTS_RETRY_AFTER: bool = (
    "retry_after" in inspect.signature(UpdateFailed.__init__).parameters
)

# Интервал между poll'ами /scenario/v2/scenario + /scenario/v2/home/variable/at_home.
# 5 минут — список сценариев меняется редко (CRUD руками пользователя),
# at_home чаще, но HA-side switch.set_at_home делает optimistic update,
# так что чтение нужно только для side-effect detection.
SCENARIO_POLL_INTERVAL_SEC = 300

# Polling cadence для /inventory/ota-upgrades — реже чем сценарии:
# OTA-релизы выходят редко (раз в недели), но проверка раз в час даёт
# приемлемый latency показывая «доступное обновление» в HA UI.
OTA_POLL_INTERVAL_SEC = 3600

# /devices/{id}/discovery — для bridges/hubs возвращает список paired
# sub-devices + статусы. Меняется при добавлении нового устройства,
# что редко; раз в час достаточно для diagnostic visibility.
DISCOVER_POLL_INTERVAL_SEC = 3600

# /devices/indicator/values — настройки LED-индикатора колонок. Меняется
# редко (только из приложения Sber пользователем); часовой poll даёт
# свежие данные без нагрузки.
INDICATOR_POLL_INTERVAL_SEC = 3600

# Категории, которые рассматриваются как «хабы» — для них дёргается
# /devices/{id}/discovery. Sber-speaker (SberBoom Home) выступает как
# Zigbee+Matter hub, intercom иногда несёт sub-streams.
# Ответы, означающие «аккаунту этот эндпоинт недоступен»: опрос отключается
# молча, это не сбой и не повод беспокоить пользователя.
UNSUPPORTED_STATUS_CODES = frozenset({403, 404, 405, 501})

HUB_CATEGORIES: frozenset[str] = frozenset({"hub", "sber_speaker", "intercom"})

# Минимальный интервал между перечитками /v18-настроек, форсированными
# gateway-WS push'ем колонки. Push'и приходят пачками (несколько attrs за раз),
# поэтому дебаунсим, чтобы не дёргать REST-канал на каждый.
STAROS_WS_TRIGGER_MIN_INTERVAL_SEC = 15

# Окно после записи настройки колонки, в течение которого автоматические
# перечитки /v18 пропускаются (сервер ещё отдаёт старое значение). Защита
# optimistic-состояния от преждевременного затирания.
STAROS_WRITE_COOLDOWN_SEC = 12


class ThrottledPoll:
    """Throttle-состояние одного best-effort polling-домена.

    Общий паттерн для scenarios/OTA/discovery/indicator: не чаще
    ``interval`` секунд; при исключении в action — disable до manual
    refresh (``reset()``). Раньше это было 4 копии одинакового
    if/try/except/finally в coordinator (~80 строк) — см. SOLID-аудит.
    """

    __slots__ = (
        "disabled",
        "interval",
        "last_error",
        "last_poll_at",
        "name",
        "retry_at",
        "unsupported",
    )

    def __init__(self, interval: float, name: str) -> None:
        self.interval = interval
        self.name = name
        self.disabled: bool = False
        self.last_poll_at: float | None = None
        # Почему отключён: «не поддерживается» (ответ 403/404/405/501 —
        # аккаунту этот эндпоинт недоступен) — ожидаемо и не требует действий;
        # любой другой сбой — повод показать пользователю.
        self.unsupported: bool = False
        self.last_error: str | None = None
        # Не раньше этого момента (epoch seconds): облако ответило 429.
        self.retry_at: float = 0.0

    def due(self, now: float) -> bool:
        """True если пора поллить (не disabled, интервал и пауза 429 прошли)."""
        if self.disabled or now < self.retry_at:
            return False
        return self.last_poll_at is None or now - self.last_poll_at >= self.interval

    def defer(self, now: float, delay: float) -> None:
        """Отложить опрос на ``delay`` секунд от ``now`` (ответ 429), не отключая его."""
        self.retry_at = now + delay

    def reset(self) -> None:
        """Manual refresh — снять disable-флаг."""
        self.disabled = False
        self.unsupported = False
        self.last_error = None


def _optimistic_staros_state(platform: Platform, value: Any) -> Any:
    """HA-представление нового значения настройки колонки (optimistic)."""
    if platform is Platform.SWITCH:
        return STATE_ON if value else STATE_OFF
    if platform is Platform.SELECT:
        return str(value)
    return value


def _staros_access_denied(err: Exception) -> bool:
    """True, если канал настроек колонок недоступен этому входу.

    `AuthError` — токен не принят и после refresh; `ApiError(403)` — доступ
    запрещён (транспорт не обновляет токен на 403). В обоих случаях
    повторять опрос бессмысленно.
    """
    if isinstance(err, CoreAuthError):
        return True
    return isinstance(err, CoreApiError) and err.status_code == 403


def _rate_limit_delay(retry_after: float | None) -> float:
    """Пауза в секундах по ``RateLimitError.retry_after``: умолчание и верхняя граница."""
    if retry_after is None:
        return RATE_LIMIT_DEFAULT_BACKOFF_SEC
    return min(max(retry_after, 0.0), RATE_LIMIT_MAX_BACKOFF_SEC)


def _as_float(value: Any) -> float:
    """Best-effort приведение к float (для полос эквалайзера)."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


type SberHomeConfigEntry = ConfigEntry[SberHomeCoordinator]


class SberHomeCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator to manage fetching SberHome data."""

    consecutive_failures: int = 0
    """Обновлений подряд, завершившихся ошибкой; обнуляется успешным обновлением."""

    last_error: dict[str, Any] | None = None
    """Последняя ошибка обновления: ``{"kind", "message", "at"}``.

    Не сбрасывается после восстановления: «что сломалось час назад» тоже
    полезно, а свежесть видна по ``at``."""

    config_entry: SberHomeConfigEntry

    _rate_limited_until: float = 0.0
    """``time.monotonic()``, раньше которого опрос не обращается к облаку (ответ 429)."""

    _rate_limit_episode: bool = False
    """Идёт серия ответов 429 (для отладочной записи о снятии ограничения)."""

    _poll_unavailable_logged: bool = False
    """Потеря связи с облаком при опросе уже записана в журнал предупреждением.

    Свой флаг, а не ``last_update_success``: WS-push и optimistic-патчи
    выставляют ``last_update_success = True`` посреди недоступности REST (облако
    отвечает 429 или 5xx, а push продолжает приходить). Встроенный журнал
    DataUpdateCoordinator смотрит на этот флаг и при живом WebSocket писал
    ошибку на каждый неудачный опрос, а о возвращении не писал вовсе. Флаг
    сбрасывает только удачный опрос."""

    _ws_unavailable_logged: bool = False
    """Потеря WebSocket-соединения уже записана в журнал предупреждением.

    Живёт на координаторе, а не на клиенте WebSocket: после серии неудачных
    подключений клиент завершается и следующий опрос создаёт новый, а запись
    о потере связи должна остаться одной на весь период без соединения."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: SberHomeConfigEntry,
        sber_api: SberAPI,
        transport: HttpTransport,
        auth_manager: AuthManagerProtocol,
        staros_settings_api: StarosSettingsAPI | None = None,
        *,
        shared_http: httpx.AsyncClient | None = None,
    ) -> None:
        """Create the coordinator for one config entry.

        Args:
            hass: Home Assistant instance.
            entry: Config entry the coordinator serves.
            sber_api: SberID API wrapper (PKCE refresh, legacy flow).
            transport: Gateway HTTP transport.
            auth_manager: Token provider for the gateway and WebSocket.
            staros_settings_api: Smart speaker settings API, if a token exists.
            shared_http: httpx client shared by ``sber_api`` and the transports.
                The coordinator takes ownership and closes it in
                :meth:`async_shutdown`.
        """
        settings = read_settings(entry.options)
        scan_interval = settings[CONF_SCAN_INTERVAL]
        buffer_size = settings[CONF_DEVTOOLS_BUFFER_SIZE]
        super().__init__(
            hass,
            LOGGER,
            name=DOMAIN,
            config_entry=entry,
            update_interval=timedelta(seconds=scan_interval),
        )
        self.audio: SpeakerAudioManager | None = None
        self.sber_api = sber_api
        # AuthManager + HttpTransport теперь напрямую на координаторе.
        # HomeAPI оболочка удалена в PR #6 (v5.0.0) — coordinator владеет
        # обоими ресурсами и закрывает их через async_shutdown.
        self._auth_manager = auth_manager
        self._transport = transport
        self._user_update_interval = timedelta(seconds=scan_interval)
        # WebSocket — lazy, после первого успешного polling refresh.
        self._ws_client: WebSocketClient | None = None
        self._ws_task: asyncio.Task | None = None
        # Shared httpx.AsyncClient injected by `async_setup_entry` — один
        # pool на SberAPI/AuthManager/HttpTransport. Закрывается в async_shutdown.
        self._shared_http: httpx.AsyncClient | None = shared_http
        # SberClient — eager-built фасад поверх transport.
        # Все Sber-API вызовы идут через client, state_cache — shared
        # инстанс из client.state (refresh() пишет именно в неё).
        # Закрывает архитектурный долг (CLAUDE.md, парадигма пункт 6:
        # «один публичный фасад SberClient для 80% задач»).
        self._client: SberClient = SberClient(transport=transport)
        # StateCache — typed single source of truth (devices + groups + rooms).
        # Alias на client.state — refresh() через aiosber наполняет её.
        self.state_cache: StateCache = self._client.state
        # sbermap entities cache (rebuilt from state_cache after each refresh).
        self.entities: dict[str, list[HaEntityData]] = {}
        self.stereo_pairs: dict[str, Pair] = {}
        self.stereo_bindings: dict[str, str] = {}
        # Обслуживание реестра — видимое состояние вместо молчаливого best-effort.
        self.registry_maintenance_failures: int = 0
        self.last_prune_removed: int = 0
        # Перевод выбора на стабильный ключ мог быть отложен из-за неполной выдачи.
        self.selection_migration_pending: bool = False
        # Stats для panel (PR #12) — count + last timestamps.
        self.last_polling_at: float | None = None
        self.polling_count: int = 0
        self.error_count: int = 0
        # Ring buffer WS/command сообщений + panel subscribers — вынесено
        # в WsDevToolsRecorder (SOLID). Алиас _ws_log шарит тот же буфер для
        # websocket_api/log.py; подписка панели — через ws_devtools.subscribe.
        self.ws_devtools = WsDevToolsRecorder(maxlen=buffer_size)
        self._ws_log = self.ws_devtools.log
        # DevTools #1: per-device state-payload diff collector.  Fed by
        # every WS DEVICE_STATE push and by polling refresh; empty deltas
        # (identical-to-prior) are dropped so the DevTools log shows only
        # real changes.
        self.diff_collector = DiffCollector(maxlen=buffer_size)
        # DevTools #5: schema validator — catches API drift by checking
        # every inbound reported_state against AttributeValueType enum
        # + known AttrKey list.  Unknown keys and malformed type/value
        # pairs surface as warnings instead of silently producing None
        # typed accessors.
        self.validation_collector = ValidationCollector(maxlen=buffer_size)
        # DevTools #4: outbound command tracker.  Each PUT /state is
        # recorded; subsequent reported_state observations confirm (or
        # time out, "silent_rejection") the command.  Sber protocol has
        # no correlation id, so this is how we detect when a command
        # was accepted-by-HTTP but not-applied-by-device.
        self.command_tracker = CommandTracker(
            maxlen=buffer_size, command_timeout=float(settings[CONF_COMMAND_TIMEOUT])
        )
        # Sber scenarios + at_home variable. Поллятся раз в N tick'ов
        # (см. _SCENARIO_POLL_INTERVAL_SEC ниже) — отдельно от device tree,
        # чтобы не нагружать API: список меняется редко (CRUD руками
        # пользователя), и быстрая реактивность здесь не нужна.
        self.scenarios: list[ScenarioDto] = []
        # Дома аккаунта [{"id","name"}] и переменная at_home ПО КАЖДОМУ дому.
        # Endpoint /home/variable/at_home требует ?home_id= (иначе gateway 400),
        # и значение своё у каждого дома — поэтому per-home, а не глобально.
        self.homes: list[dict[str, str]] = []
        self.at_home: dict[str, bool] = {}
        self._home_variable_refresh_task: asyncio.Task[None] | None = None
        self._home_variable_refresh_pending = False
        self._home_variable_refresh_shutdown = False
        # Throttle-состояния best-effort polling-доменов. Один общий
        # паттерн (см. ThrottledPoll + _throttled_poll): не чаще interval,
        # disable-on-error до manual refresh.
        self._scenarios_poll = ThrottledPoll(SCENARIO_POLL_INTERVAL_SEC, "Scenario")
        # OTA upgrades: device_id → upgrade_info dict из /inventory/ota-upgrades.
        # Используется UpdateEntity per-device.
        self.ota_upgrades: dict[str, Any] = {}
        self._ota_poll = ThrottledPoll(OTA_POLL_INTERVAL_SEC, "OTA")
        # /devices/{id}/discovery results: device_id → discovery dict.
        # Зайдём только для hub-устройств (см. HUB_CATEGORIES).
        # Diagnostic-only, exposed via sensor platform для visibility.
        self.discovery_info: dict[str, dict[str, Any]] = {}
        self._discover_poll = ThrottledPoll(DISCOVER_POLL_INTERVAL_SEC, "Discovery")
        # Sber-wide LED indicator colors — настройки кольца на колонках.
        # Не per-device, а одна настройка на аккаунт (как в приложении Сбер).
        self.indicator_colors: IndicatorColors | None = None
        self._indicator_poll = ThrottledPoll(INDICATOR_POLL_INTERVAL_SEC, "Indicator")
        # Настройки умных колонок Сбера (server-driven UI). Отдельный
        # канал/токен от gateway-устройств, поэтому свой api + кэш.
        # Ключ кэша сущностей — serial колонки. Домен best-effort:
        # ошибка poll'а не валит основной refresh; AuthError выключает
        # домен целиком (SMS-вход не даёт нужный токен).
        self._staros_api = staros_settings_api
        self._equalizer_lock = asyncio.Lock()
        self.staros_settings_entities: dict[str, list[StarosSettingEntity]] = {}
        self.staros_devices: list[StarosDeviceDto] = []
        self._staros_poll = ThrottledPoll(STAROS_SETTINGS_POLL_INTERVAL_SEC, "StarosSettings")
        # Троттл для перечитки /v18 по gateway-WS push колонки: изменения режимов
        # (детский/возрастной и т.п.) зеркалятся в gateway reported_state и
        # приходят push'ем — по нему форсируем staros-опрос (не чаще, чтобы не
        # штормить). Сам эквалайзер в gateway не зеркалится (только /v18).
        self._staros_ws_trigger_at: float | None = None
        # Cooldown после записи настройки колонки: сразу после команды сервер
        # /v18 ещё какое-то время отдаёт СТАРОЕ значение, поэтому автоматические
        # перечитки (WS-push, пассивный опрос) в этом окне пропускаются — иначе
        # они затирают optimistic и тумблер «откатывается». Ручное «Обновить»
        # cooldown игнорирует.
        self._staros_write_cooldown_until: float = 0.0
        # Listener registry (v5.5.0): YAML-managed map Sber-events → HA events.
        # Заполняется в __init__.py:async_setup_entry из CONFIG_SCHEMA.
        # До setup'а — пустой registry, find_matching возвращает [].
        self.listener_registry: ListenerRegistry = ListenerRegistry()

        # Voice-intent dispatcher (Phase 10, issue #35) — вынесен в
        # intent_dispatcher.py (SOLID-аудит: coordinator был God Object).
        # DI: client — lazy property, registry подменяется YAML-reload'ом,
        # поэтому оба через getter.
        self.intent_dispatcher = IntentDispatcher(
            hass,
            get_client=lambda: self.client,
            state_cache=self.state_cache,
            get_listener_registry=lambda: self.listener_registry,
        )

        # TTS surrogate (v5.6.0, EXPERIMENTAL):
        # home_id → surrogate scenario_id cache.  In-memory only, reload =
        # rediscover at first call.  TtsSurrogateService держит логику
        # lookup-or-create + edit-then-run.
        self.tts_surrogates: dict[str, str] = {}
        self.tts_service: TtsSurrogateService = TtsSurrogateService(self)

        # TTC (text-to-command) surrogate — колонка ВЫПОЛНЯЕТ текст как команду
        # ассистенту (голый HEAD_DIALOG_COMMAND). Тот же lookup-or-create +
        # edit-then-run механизм, отдельный кэш и marker.
        self.ttc_surrogates: dict[str, str] = {}
        self.ttc_service: TtcSurrogateService = TtcSurrogateService(self)
        self.voice_service = VoiceCommandService(self)

    @property
    def devices(self) -> dict[str, DeviceDto]:
        """Typed device cache — делегирует к StateCache."""
        return self.state_cache.get_all_devices()

    @property
    def enabled_devices(self) -> dict[str, DeviceDto]:
        """Только устройства, выбранные пользователем в панели.

        `devices` отдаёт весь state_cache, включая то, что пользователь не
        выбирал: кэш нужен целиком, иначе панели нечего было бы показывать в
        списке доступного. Платформы обязаны ходить сюда, а не в `devices`,
        иначе интеграция создаст сущности для чужих устройств и протащит их в
        Home Assistant мимо opt-in выбора (issue #45).

        None в `enabled_device_ids` означает «выбор не настроен» — это старые
        установки, где показывалось всё, и ломать их нельзя.
        """
        enabled = self.enabled_device_ids
        all_devices = self.state_cache.get_all_devices()
        if enabled is None:
            return all_devices
        return {device_id: dto for device_id, dto in all_devices.items() if device_id in enabled}

    @property
    def groups(self) -> dict[str, UnionDto]:
        """Typed group cache — делегирует к StateCache."""
        return self.state_cache.get_all_groups()

    @property
    def ws_connected(self) -> bool:
        """WS connection status for panel."""
        return self._ws_client.is_connected if self._ws_client is not None else False

    @property
    def rate_limited(self) -> bool:
        """Идёт ли пауза после ответа облака 429: опрос устройств не уходит в облако."""
        return self._rate_limited_until > time.monotonic()

    @property
    def auth_manager(self) -> AuthManagerProtocol:
        """AuthManager (SberID или CSAFront) для panel status + WS handshake."""
        return self._auth_manager

    @property
    def client(self) -> SberClient:
        """SberClient facade — eager-built поверх HttpTransport.

        Это **public entry point** для всех Sber-API вызовов в coordinator
        и WS endpoints. `client.state` — shared StateCache, идентичный
        `coordinator.state_cache`.

        Lifecycle: shared httpx закрывается в async_shutdown через
        `_shared_http.aclose()`. SberClient.aclose не вызываем, чтобы
        избежать double-close.
        """
        return self._client

    @property
    def enum_dictionary(self) -> dict[str, list[str]]:
        """Sber enum reference (`/devices/enums`).

        Подтягивается best-effort при первом успешном refresh; пуст
        пока что-то не вернулось. Используется как fallback-источник для
        select.options там, где `device.attributes[].enum_values` пуст
        (Sber не всегда инлайнит enum в DTO).
        """
        return self.state_cache.get_enums()

    def enum_values_for(self, attribute_key: str) -> list[str]:
        """Shortcut: список enum-значений для конкретного attribute_key."""
        return self.state_cache.get_enum_values(attribute_key)

    async def _async_setup(self) -> None:
        """Perform initial setup on first coordinator refresh."""
        LOGGER.debug("Coordinator initial setup complete")

    def apply_settings(self, options: dict[str, Any]) -> None:
        """Применить живые настройки без перезагрузки записи.

        Интервал опроса вступает в силу сразу, если WebSocket не подключён
        (при живом WS действует свой, более редкий интервал); буферы DevTools
        меняют ёмкость с сохранением новых записей; таймаут команд действует
        со следующей проверки.

        Args:
            options: Параметры записи (``entry.options``).
        """
        settings = read_settings(options)
        self._user_update_interval = timedelta(seconds=settings[CONF_SCAN_INTERVAL])
        self.update_interval = self._desired_update_interval()
        size = int(settings[CONF_DEVTOOLS_BUFFER_SIZE])
        self.ws_devtools.resize(size)
        self._ws_log = self.ws_devtools.log
        self.diff_collector.resize(size)
        self.validation_collector.resize(size)
        self.command_tracker.resize(size)
        self.command_tracker.set_command_timeout(float(settings[CONF_COMMAND_TIMEOUT]))

    def _desired_update_interval(self) -> timedelta:
        """Интервал polling в зависимости от WS connection state.

        WS доставляет `DEVICE_STATE` push'ами — state changes приходят
        мгновенно. Tree polling нужен только для:
        - Discovery новых устройств (WS не шлёт device add/remove).
        - Rename устройств/комнат, group changes.
        - Safety net если WS молча упадёт (помимо reconnect loop).

        Возвращает `WS_CONNECTED_SCAN_INTERVAL` когда WS жив (10 мин),
        `_user_update_interval` когда WS offline (user-setting, default 30 сек).
        """
        if self.ws_connected:
            return timedelta(seconds=WS_CONNECTED_SCAN_INTERVAL)
        return self._user_update_interval

    @callback
    def _async_apply_push_data(self, data: dict[str, Any]) -> None:
        """Опубликовать частичное обновление данных, не сдвигая таймер опроса.

        Для WS-push'ей, optimistic-патчей после команд и точечных перечиток
        доменов (сценарии, OTA, индикатор, настройки колонок). Штатный
        ``async_set_updated_data`` переносит следующий плановый опрос на
        полный интервал от момента вызова и отменяет ожидающий
        ``async_request_refresh``: при живом WS (интервал 10 мин) любое
        устройство, присылающее push чаще, навсегда откладывало полный
        опрос — а с ним фоновые опросы, чистку пропавших устройств и
        переименования. Здесь данные и ``last_update_success`` меняются так
        же, слушатели оповещаются так же, но расписание не трогается.

        Если таймер не взведён (например, после сбоя авторизации опрос
        остановлен), он взводится заново — как делал ``async_set_updated_data``;
        уже взведённый таймер не переносится.

        Args:
            data: Новое значение ``coordinator.data``.
        """
        self.data = data
        self.last_update_success = True
        if self._listeners and self._unsub_refresh is None and not self._shutdown_requested:
            self._schedule_refresh()
        self.async_update_listeners()

    on_health_changed: Callable[[], None] | None = None
    """Хук после каждого обновления (успешного или нет) — обновляет Repairs.

    Задаётся в ``async_setup_entry``; координатор не знает про реестр
    замечаний, а юнит-тесты, собирающие его через ``__new__``, — про хук."""

    def _notify_health_changed(self) -> None:
        if self.on_health_changed is None:
            return
        try:
            self.on_health_changed()
        except Exception:  # pragma: no cover — Repairs не должны ломать обновление
            LOGGER.exception("Health hook failed")

    def _record_update_error(self, err: Exception) -> None:
        """Учесть неудачное обновление: счётчики и описание последней ошибки."""
        self.error_count += 1
        self.consecutive_failures += 1
        self.last_error = {"kind": type(err).__name__, "message": str(err)[:500], "at": time.time()}
        self._notify_health_changed()

    def _background_polls(self) -> tuple[ThrottledPoll, ...]:
        return (
            self._scenarios_poll,
            self._ota_poll,
            self._discover_poll,
            self._indicator_poll,
            self._staros_poll,
        )

    def background_poll_states(self) -> list[dict[str, Any]]:
        """Отключённые фоновые опросы с причиной: ``failed`` или ``unsupported``."""
        return [
            {
                "name": poll.name,
                "state": "unsupported" if poll.unsupported else "failed",
                "error": poll.last_error,
            }
            for poll in self._background_polls()
            if poll.disabled
        ]

    def reset_background_polls(self) -> None:
        """Снять отключение со всех фоновых опросов и выполнить их при следующем обновлении."""
        for poll in self._background_polls():
            poll.reset()
            poll.last_poll_at = None

    def disabled_background_polls(self) -> list[str]:
        """Имена фоновых опросов, отключившихся после сбоя (не «не поддерживается»)."""
        polls = (
            self._scenarios_poll,
            self._ota_poll,
            self._discover_poll,
            self._indicator_poll,
            self._staros_poll,
        )
        return [poll.name for poll in polls if poll.disabled and not poll.unsupported]

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from the SberHome API."""
        remaining = min(self._rate_limited_until - time.monotonic(), RATE_LIMIT_MAX_BACKOFF_SEC)
        if remaining > RATE_LIMIT_SCHEDULE_SLACK_SEC:
            # Облако просило подождать: внеплановый опрос («Обновить» в панели,
            # переподключение WebSocket) тоже не уходит раньше срока. Следующий
            # опрос — ровно к концу паузы, а не через полный интервал после неё.
            failure = self._rate_limited_failure(remaining)
            self._mark_poll_unavailable(failure)
            raise failure
        # Опрос действительно идёт в облако: на HA без
        # ``UpdateFailed(retry_after=)`` пауза могла растянуть или сжать
        # интервал. Возвращаем штатный сразу, а не после первого успеха —
        # иначе ошибка 5xx/сети после короткого отказа внутри паузы оставила
        # бы опрос раз в пару секунд. Новый 429 снова выставит паузу.
        desired_interval = self._desired_update_interval()
        if self.update_interval != desired_interval:
            self.update_interval = desired_interval
        try:
            # Multi-home aware refresh через aiosber — 4 параллельных flat-list
            # запроса + naполняет state_cache, raw_devices, enums.
            await self.client.device_service.refresh()
            LOGGER.debug(
                "Updated %d devices from API",
                len(self.state_cache.get_all_devices()),
            )
            self.last_polling_at = time.time()
            self.polling_count += 1
            self.consecutive_failures = 0
            self._rate_limited_until = 0.0
            if self._rate_limit_episode:
                self._rate_limit_episode = False
                # Возвращение связи одной записью INFO пишет
                # _mark_poll_recovered — здесь без дубля.
                LOGGER.debug("Облако Сбера сняло ограничение частоты запросов")
            # Параллельно строим типизированные DTO + кэш sbermap-сущностей.
            self._rebuild_entities_from_state_cache()
            # DevTools #1 state-diff: record per-device deltas for this
            # polling refresh too.  Most of the time polling brings
            # no news when WS is alive, but during WS outages it's the
            # only signal the collector will see — keeping both paths
            # fed means DevTools stays accurate regardless.
            #
            # DevTools #4 command tracker: polling is also a valid way
            # to confirm outbound commands (especially while WS is down);
            # feed every device's reported_state into the tracker.
            try:
                for dev_id, dto in self.state_cache.get_all_devices().items():
                    reported_dicts = [a.to_dict() for a in dto.reported_state]
                    self.diff_collector.update(dev_id, reported_dicts, source="polling")
                    self.command_tracker.observe_reported_state(
                        dev_id, reported_dicts, source="polling"
                    )
                    self.validation_collector.observe_reported_state(dev_id, reported_dicts)
                # Close any commands that have been pending past the timeout.
                self.command_tracker.sweep()
            except Exception:  # pragma: no cover — defence in depth
                LOGGER.exception("DevTools hooks failed during polling")
            # Cleanup stale devices: если устройство пропало из Sber API
            # (user удалил его в приложении Sber или отвязал через panel),
            # удалим запись из device_registry — иначе на странице конфигурации
            # интеграции накапливаются "призраки".
            self._prune_stale_devices()
            # Перевод выбора на стабильный ключ мог быть отложен на setup из-за
            # неполной выдачи. Повторяем при первом же пригодном опросе, а не
            # ждём следующего запуска Home Assistant.
            await self._maybe_retry_selection_migration()
            # Sber scenarios + at_home — отдельный poll-cadence
            # (SCENARIO_POLL_INTERVAL_SEC), чтобы не нагружать API на
            # каждый device tick. Best-effort: ошибка не валит refresh.
            await self._maybe_poll_scenarios()
            await self._maybe_poll_ota()
            await self._maybe_poll_discovery()
            await self._maybe_poll_indicator()
            await self._maybe_poll_staros()
            self._notify_health_changed()
            # Adaptive polling: когда WS connected, ослабляем polling до
            # 10 мин — WS уже шлёт real-time `reported_state` push'ами.
            # Tree polling нужен только для discovery новых устройств,
            # rename/group changes (WS их не покрывает) и safety net.
            # Когда WS offline — возвращаемся к user-интервалу (default 30 сек).
            desired_interval = self._desired_update_interval()
            if self.update_interval != desired_interval:
                self.update_interval = desired_interval
        # Запросы идут через aiosber: его иерархия SberError →
        # AuthError/NetworkError/ApiError. Без явного перехвата транзиентная
        # DNS-икота (`[Errno -3] Try again`) утекала бы как «Unexpected error
        # fetching data» ERROR+traceback (issue #35).
        #
        # Журнал о потере и возвращении связи ведёт _mark_poll_unavailable /
        # _mark_poll_recovered: одно предупреждение на период недоступности,
        # одна запись INFO о возвращении, подробности каждой попытки — debug.
        except RateLimitError as err:
            self._record_update_error(err)
            delay = self._start_rate_limit_window(err.retry_after)
            # Короткий Retry-After не делает опрос чаще штатного интервала.
            wait = max(delay, self._desired_update_interval().total_seconds())
            failure = self._rate_limited_failure(wait, err)
            self._mark_poll_unavailable(failure)
            raise failure from err
        except CoreAuthError as err:
            self._record_update_error(err)
            auth_failure = ConfigEntryAuthFailed(f"Authentication failed: {err}")
            self._mark_poll_unavailable(auth_failure)
            raise auth_failure from err
        except CoreSberError as err:
            self._record_update_error(err)
            api_failure = UpdateFailed(f"Error communicating with API: {err}")
            self._mark_poll_unavailable(api_failure)
            raise api_failure from err

        # WebSocket — additive: запускаем после первого успешного refresh,
        # чтобы AuthManager уже имел валидный companion-токен (handshake
        # реюзает его). При разрыве — auto-reconnect внутри WebSocketClient,
        # polling остаётся fallback'ом.
        #
        # Проверяем `.done()`, а не только `is None`: после
        # max_consecutive_failures WS task завершается, но объект task
        # остаётся в `_ws_task`. Без `.done()` условие не сработает и WS
        # больше никогда не рестартанёт — останется только polling.
        if self._ws_task is None or self._ws_task.done():
            self._start_ws_task()

        data = self._derive_data()
        self._mark_poll_recovered()
        return data

    def _mark_poll_unavailable(self, failure: Exception) -> None:
        """Записать неудачный опрос: предупреждение один раз на период недоступности.

        Первый сбой после удачного опроса (или после запуска) пишется
        предупреждением, следующие — debug, пока опрос снова не пройдёт. Пока
        идёт первое обновление при настройке записи, только debug: об ошибке
        настройки сообщает сам Home Assistant (``ConfigEntryNotReady``), и
        DataUpdateCoordinator там тоже не пишет свою.

        Встроенную ошибку DataUpdateCoordinator («Error fetching sberhome
        data») подавляет ``last_update_success = False`` до ``raise``: он пишет
        её, только когда флаг истинен, а push между опросами делает флаг
        истинным, и ошибка повторялась бы на каждом опросе. Между присваиванием
        и ``raise`` нет ``await`` — снаружи разницы не видно, флаг и так
        становится ложным.

        Args:
            failure: Исключение, которое опрос сейчас поднимет (его текст —
                причина в журнале).
        """
        self.last_update_success = False
        entry = getattr(self, "config_entry", None)
        if entry is not None and entry.state is ConfigEntryState.SETUP_IN_PROGRESS:
            LOGGER.debug("Первое обновление SberHome не удалось: %s", failure)
            return
        if self._poll_unavailable_logged:
            LOGGER.debug("Облако Сбера всё ещё недоступно: %s", failure)
            return
        self._poll_unavailable_logged = True
        LOGGER.warning("Облако Сбера недоступно, сущности SberHome недоступны: %s", failure)

    def _mark_poll_recovered(self) -> None:
        """Отметить удачный опрос: одна запись INFO, если потеря связи была записана.

        ``last_update_success = True`` до возврата из ``_async_update_data``
        подавляет встроенную запись DataUpdateCoordinator «Fetching sberhome
        data recovered» — иначе возвращение попадало бы в журнал дважды (или
        ни разу, если push уже выставил флаг).
        """
        self.last_update_success = True
        if self._poll_unavailable_logged:
            self._poll_unavailable_logged = False
            LOGGER.info("Связь с облаком Сбера восстановлена")

    def _start_rate_limit_window(self, retry_after: float | None) -> float:
        """Начать паузу после ответа 429.

        В журнал — только debug: причину и срок паузы несёт текст
        ``UpdateFailed``, который ``_mark_poll_unavailable`` один раз пишет
        предупреждением при потере связи.

        Args:
            retry_after: Секунды из заголовка ``Retry-After`` или None.

        Returns:
            Длительность паузы в секундах.
        """
        delay = _rate_limit_delay(retry_after)
        self._rate_limited_until = time.monotonic() + delay
        if not self._rate_limit_episode:
            self._rate_limit_episode = True
            LOGGER.debug(
                "Облако Сбера ограничило частоту запросов — следующий опрос "
                "не раньше чем через %.0f с",
                delay,
            )
        return delay

    def _rate_limited_failure(self, wait: float, err: Exception | None = None) -> UpdateFailed:
        """``UpdateFailed``, откладывающий следующий плановый опрос на ``wait``.

        На HA без ``UpdateFailed(retry_after=)`` растягивается
        ``update_interval``; штатный интервал возвращает следующий опрос, ушедший
        в облако.

        Args:
            wait: Секунды до следующего планового опроса.
            err: Исходный ``RateLimitError`` (для текста ошибки).

        Returns:
            Исключение для ``raise``.
        """
        message = f"Rate limited by Sber cloud, next update in {wait:.0f}s"
        if err is not None:
            message = f"{message}: {err}"
        if _UPDATE_FAILED_SUPPORTS_RETRY_AFTER:
            return UpdateFailed(message, retry_after=wait)
        self.update_interval = timedelta(seconds=wait)
        return UpdateFailed(message)

    # ------------------------------------------------------------------
    # Sbermap entities cache — typed DeviceDto + HaEntityData
    # ------------------------------------------------------------------

    def _rebuild_entities_from_state_cache(self) -> None:
        """Пересобрать `self.entities` из ТЕКУЩЕГО state_cache — БЕЗ перезаписи.

        Используется после optimistic `patch_device_desired` — state_cache
        уже содержит свежий desired_state, нам нужно только перемапить entities.
        Вызывать `_rebuild_dto_caches` в этом случае опасно: он перезаписывает
        state_cache из кэшированного tree (устаревшего), и optimistic patch
        теряется → UI flicker (ON → OFF → ON).
        """
        all_devices = self.state_cache.get_all_devices()
        self.stereo_pairs = index_pairs(
            all_devices, {uid: self.state_cache.device_home_id(uid) for uid in all_devices}
        )
        # A recreated pair can coexist with its old, empty parent in one response.
        # Transfer ownership to the confirmed parent before retaining partial states.
        previous = getattr(self, "stereo_bindings", {})
        bindings = {uid: pair.pair_id for uid, pair in self.stereo_pairs.items() if pair.pair_id}
        claimed = set(bindings.values())
        for uid, digest in previous.items():
            if uid in self.stereo_pairs and uid not in bindings and digest not in claimed:
                bindings[uid] = digest
        self.stereo_bindings = bindings
        enabled = self.enabled_device_ids
        self.entities = {
            uid: map_device_to_entities(dto, pair=self.stereo_pairs.get(uid))
            for uid, dto in all_devices.items()
            if enabled is None or uid in enabled
        }

    def _derive_data(self) -> dict[str, Any]:
        """Derive coordinator.data from state_cache (for HA framework compat).

        Returns dict[device_id → dto.to_dict()] filtered by enabled_device_ids.
        """
        all_devices = self.state_cache.get_all_devices()
        enabled = self.enabled_device_ids
        if enabled is not None:
            all_devices = {k: v for k, v in all_devices.items() if k in enabled}
        return {did: dto.to_dict() for did, dto in all_devices.items()}

    async def _maybe_retry_selection_migration(self) -> None:
        """Догнать отложенный перевод выбора на стабильный ключ."""
        if not getattr(self, "selection_migration_pending", False):
            return
        try:
            from .selection_migration import async_migrate_selection

            if await async_migrate_selection(self.hass, self.config_entry, self):
                self.selection_migration_pending = False
        except Exception:  # noqa: BLE001 — не роняем refresh
            LOGGER.warning("Повтор перевода выбора устройств не удался", exc_info=True)

    def _prune_stale_devices(self) -> None:
        """Обслуживание реестра устройств после успешного опроса.

        Счётчики промахов живут в ``hass.data`` под ключом записи. Выгрузка
        записи (в том числе перезагрузка) их удаляет, как и остальные данные
        записи, — отсрочка удаления начинается заново, как после рестарта HA.
        Удаление при этом только откладывается, а не происходит раньше.

        Сбои считаются отдельно: тихая уборка, которая может годами не работать
        и молчать об этом, — ровно то, из-за чего причину искали вслепую.
        """
        if self.config_entry is None:
            return

        counters_key = entry_data_key(ENTRY_DATA_PRUNE_MISSES, self.config_entry.entry_id)
        store = self.hass.data if isinstance(self.hass.data, dict) else None
        if store is not None:
            counters = store.setdefault(counters_key, {})
        else:
            # Запасной вариант, когда hass подменён: отсрочка продолжает
            # работать, просто не переживает перезагрузку интеграции.
            counters = self.__dict__.setdefault("_prune_misses", {})
        service = getattr(self.client, "device_service", None)
        # Строго `is True`: признак неполной выдачи — настоящий флаг, а не любое
        # правдоподобное значение. Иначе достаточно подменить слой работы с API
        # заглушкой, чтобы обслуживание реестра молча выключилось навсегда.
        degraded = getattr(service, "last_refresh_degraded", False) is True

        try:
            removed = prune_stale_devices(
                self.hass,
                self.config_entry.entry_id,
                self.state_cache,
                self.enabled_device_ids,
                degraded=degraded,
                miss_counters=counters,
            )
        except Exception:  # noqa: BLE001 — обслуживание не должно ронять опрос
            # getattr: координатор в тестах создаётся в обход __init__.
            self.registry_maintenance_failures = (
                getattr(self, "registry_maintenance_failures", 0) + 1
            )
            return

        self.registry_maintenance_failures = 0
        self.last_prune_removed = removed

    # ------------------------------------------------------------------
    # Sber scenarios + at_home variable
    # ------------------------------------------------------------------
    def _scenario_api(self) -> ScenarioAPI:
        """Shortcut к SberClient.scenarios."""
        return self.client.scenarios

    async def _throttled_poll(self, poll: ThrottledPoll, action: Callable[[], Any]) -> None:
        """Generic best-effort poll: не чаще ``poll.interval``, disable-on-error.

        Схлопывает 4 бывшие копии одинакового if/try/except/finally
        (scenarios / OTA / discovery / indicator). Ответ 429 — не сбой
        эндпоинта: опрос не отключается, а откладывается по Retry-After.
        """
        now = time.time()
        if not poll.due(now):
            return
        try:
            await action()
        except RateLimitError as err:
            delay = _rate_limit_delay(err.retry_after)
            LOGGER.debug("%s polling rate limited — retry in %.0f s", poll.name, delay)
            poll.defer(now, delay)
        except Exception as err:
            LOGGER.debug(
                "%s polling failed — disabling until manual refresh",
                poll.name,
                exc_info=True,
            )
            poll.disabled = True
            poll.unsupported = (
                isinstance(err, CoreApiError)
                and getattr(err, "status_code", None) in UNSUPPORTED_STATUS_CODES
            )
            poll.last_error = f"{type(err).__name__}: {err}"[:300]
        finally:
            poll.last_poll_at = now

    async def _maybe_poll_scenarios(self) -> None:
        """Throttled poll сценариев + at_home переменной."""
        await self._throttled_poll(self._scenarios_poll, self._refresh_scenarios)

    async def _ensure_homes(self) -> None:
        """Обновить инвентарь домов; ошибка сохраняет предыдущий снимок.

        `GET /device_groups?group_type=HOME` возвращает все дома аккаунта.
        До первого успешного ответа список пуст; последующие ошибки оставляют
        последний подтверждённый список. Удалённые дома теряют at_home сразу,
        даже если следующий запрос сценариев завершится ошибкой.
        """
        try:
            homes = await self.client.groups.list(group_type="HOME")
        except Exception:
            return
        self.homes = [
            {"id": h.id, "name": (getattr(h, "name", None) or h.id)}
            for h in homes
            if getattr(h, "id", None)
        ]
        home_ids = {home["id"] for home in self.homes}
        self.at_home = {hid: value for hid, value in self.at_home.items() if hid in home_ids}

    async def _refresh_scenarios(self) -> None:
        await self._ensure_homes()
        api = self._scenario_api()
        scenarios = await api.list()
        at_home: dict[str, bool] = {}
        for home in self.homes:
            hid = home["id"]
            with contextlib.suppress(Exception):
                at_home[hid] = await api.get_at_home(hid)
        self.scenarios = scenarios
        self.at_home = at_home

    async def async_refresh_scenarios(self) -> None:
        """Manual refresh из UI — сбрасывает disable-флаг."""
        self._scenarios_poll.reset()
        await self._refresh_scenarios()
        self._scenarios_poll.last_poll_at = time.time()
        self._async_apply_push_data(self.data or {})

    async def async_execute_scenario(self, scenario_id: str) -> None:
        """Запустить Sber-сценарий по id (HA button.press).

        Через `/scenario/v2/scenario/{id}/run` (проверено 200). Прежний
        `/scenario/v2/command` — это создание именованной команды и
        возвращал 400 «CreateCommandRequest.Name required».
        """
        await self._scenario_api().run(scenario_id)

    async def async_stop_scenario(self, scenario_id: str) -> None:
        """Stop execution of the selected scenario via its dedicated cloud endpoint."""
        await self._scenario_api().stop(scenario_id)

    async def async_cancel_scenario(self, scenario_id: str) -> None:
        """Cancel the selected scenario via its dedicated cloud endpoint."""
        await self._scenario_api().cancel(scenario_id)

    async def async_set_scenario_active(self, scenario_id: str, active: bool) -> None:
        """Вкл/выкл автосрабатывание сценария + optimistic update."""
        await self._scenario_api().set_active(scenario_id, active)
        self.scenarios = [
            dataclasses.replace(s, is_active=active) if s.id == scenario_id else s
            for s in self.scenarios
        ]
        self._async_apply_push_data(self.data or {})

    # ------------------------------------------------------------------
    # OTA polling
    # ------------------------------------------------------------------
    def _inventory_api(self) -> InventoryAPI:
        return self.client.inventory

    async def _maybe_poll_ota(self) -> None:
        await self._throttled_poll(self._ota_poll, self._refresh_ota)

    async def _refresh_ota(self) -> None:
        self.ota_upgrades = await self._inventory_api().list_ota_upgrades()

    async def async_refresh_ota(self) -> None:
        """Manual refresh — UI button. Сбрасывает disable-флаг."""
        self._ota_poll.reset()
        await self._refresh_ota()
        self._ota_poll.last_poll_at = time.time()
        self._async_apply_push_data(self.data or {})

    # ------------------------------------------------------------------
    # Hub discovery polling
    # ------------------------------------------------------------------
    def _device_api(self) -> DeviceAPI:
        return self.client.devices

    def _hub_device_ids(self) -> list[str]:
        """Список device_id, для которых стоит дёргать /discovery.

        Отбирается по sbermap-resolve_category. Включает только
        категории из HUB_CATEGORIES.
        """
        from .sbermap import resolve_device_category

        result: list[str] = []
        for dev_id, dto in self.state_cache.get_all_devices().items():
            cat = resolve_device_category(dto)
            if cat in HUB_CATEGORIES:
                result.append(dev_id)
        return result

    async def _maybe_poll_discovery(self) -> None:
        await self._throttled_poll(self._discover_poll, self._refresh_discovery)

    async def _refresh_discovery(self) -> None:
        """Per-hub /discovery. Ошибки отдельных устройств скипаются
        (device мог уйти offline) — disable только на общий сбой."""
        api = self._device_api()
        new_info: dict[str, dict[str, Any]] = {}
        for dev_id in self._hub_device_ids():
            try:
                info = await api.discover(dev_id)
            except CoreApiError as err:
                # 405 Method Not Allowed = endpoint не поддерживает GET на этом
                # аккаунте/прошивке. Пробрасываем — _throttled_poll отключит
                # discovery-poll, чтобы не спамить hourly-tracebacks (issue #35).
                # 429 — тоже пробрасываем: остальные хабы под ограничением
                # получат тот же отказ, а _throttled_poll отложит опрос.
                if err.status_code == 405 or isinstance(err, RateLimitError):
                    raise
                LOGGER.debug("Discovery failed for %s — skipping", dev_id, exc_info=True)
                continue
            except Exception:
                LOGGER.debug("Discovery failed for %s — skipping", dev_id, exc_info=True)
                continue
            if isinstance(info, dict):
                new_info[dev_id] = info
        self.discovery_info = new_info

    # ------------------------------------------------------------------
    # Sber LED indicator polling
    # ------------------------------------------------------------------
    def _indicator_api(self) -> IndicatorAPI:
        return self.client.indicator

    async def _maybe_poll_indicator(self) -> None:
        await self._throttled_poll(self._indicator_poll, self._refresh_indicator)

    async def _refresh_indicator(self) -> None:
        self.indicator_colors = await self._indicator_api().get()

    async def async_set_indicator_color(self, color: IndicatorColor) -> None:
        """Записать новый цвет индикатора + optimistic update."""
        await self._indicator_api().set(color)
        if self.indicator_colors is not None:
            new_current = list(self.indicator_colors.current_colors)
            # Заменяем по id если есть, иначе добавляем.
            replaced = False
            for idx, existing in enumerate(new_current):
                if existing.id == color.id:
                    new_current[idx] = color
                    replaced = True
                    break
            if not replaced:
                new_current.append(color)
            self.indicator_colors = IndicatorColors(
                default_colors=self.indicator_colors.default_colors,
                current_colors=new_current,
            )
        self._async_apply_push_data(self.data or {})

    # ------------------------------------------------------------------
    # Настройки умных колонок Сбера (server-driven settings)
    # ------------------------------------------------------------------
    async def _maybe_poll_staros(self) -> None:
        """Throttled best-effort poll настроек колонок.

        В отличие от прочих доменов, `AuthError` (и 403) не просто отключает
        throttle до ручного refresh, а насовсем гасит домен
        (``_staros_api = None``): для SMS-входа нужного токена нет, и
        повторные попытки бессмысленны. Основной refresh при этом не падает.
        """
        if self._staros_api is None:
            return
        now = time.time()
        if not self._staros_poll.due(now):
            return
        # Не перечитываем сразу после записи — сервер ещё отдаёт старое значение.
        if now < self._staros_write_cooldown_until:
            return
        try:
            await self._refresh_staros()
        except RateLimitError as err:
            self._staros_poll.defer(now, _rate_limit_delay(err.retry_after))
            LOGGER.debug("Staros settings polling rate limited", exc_info=True)
        except Exception as err:
            if _staros_access_denied(err):
                LOGGER.warning(
                    "Настройки колонок недоступны для этого входа — отключаю домен: %s",
                    err,
                )
                self._staros_api = None
            else:
                LOGGER.debug("Staros settings polling failed", exc_info=True)
        finally:
            self._staros_poll.last_poll_at = now

    async def async_refresh_staros(self, *, respect_cooldown: bool = False) -> bool:
        """Немедленно перечитать настройки колонок (мимо интервала опроса).

        Нужно, чтобы правки, сделанные в приложении Сбера, подтягивались по
        кнопке «Обновить»/HA-action, а не ждали интервала. ``respect_cooldown``
        (для автоматических путей — WS-push) пропускает перечитку в окне сразу
        после записи, чтобы не затереть optimistic старым значением сервера.
        Возвращает True, если опрос выполнен (домен доступен).
        """
        if self._staros_api is None:
            return False
        if respect_cooldown and time.time() < self._staros_write_cooldown_until:
            return False
        try:
            await self._refresh_staros()
        except Exception as err:
            if _staros_access_denied(err):
                LOGGER.warning(
                    "Настройки колонок недоступны для этого входа — отключаю домен: %s",
                    err,
                )
                self._staros_api = None
            else:
                LOGGER.debug("Staros settings force-refresh failed", exc_info=True)
            return False
        else:
            self._staros_poll.last_poll_at = time.time()
            self._async_apply_push_data(self.data)
            return True

    async def async_dump_staros_raw(self, serial: str | None = None) -> list[dict[str, Any]]:
        """Сырые /v18-деревья настроек колонок — для диагностического дампа.

        Живой запрос к каналу настроек: возвращает исходный JSON экрана
        (с раскрытыми подэкранами) по каждой колонке, чтобы по нему строить
        поддержку новых моделей и тест-фикстуры. `serial` ограничивает одной
        колонкой. Пустой список — канал настроек недоступен (SMS-вход/reauth).
        """
        api = self._staros_api
        if api is None:
            return []
        out: list[dict[str, Any]] = []
        for dev in self.staros_devices:
            if serial and dev.serial_number != serial:
                continue
            try:
                tree = await api.get_settings_raw_deep(dev.product, dev.serial_number)
            except Exception as err:  # noqa: BLE001 — диагностика: не роняем весь дамп
                tree = {"error": f"{type(err).__name__}: {err}"}
            # Дамп предназначен для приложения к issue: вычищаем идентификаторы
            # устройства/сети из дерева и не отдаём реальный serial (псевдоним).
            out.append(
                {
                    "serial": f"device-{len(out) + 1}",
                    "product": dev.product,
                    "name": dev.name,
                    "tree": redact_staros_tree(tree),
                }
            )
        return out

    async def _refresh_staros(self) -> None:
        """Загрузить устройства + экраны настроек, перемапить в сущности."""
        api = self._staros_api
        if api is None:
            return
        devices = await api.list_devices()
        self.staros_devices = devices
        new_entities: dict[str, list[StarosSettingEntity]] = {}
        for dev in devices:
            product = dev.product
            serial = dev.serial_number
            if not product or not serial:
                continue
            screen = await api.get_settings_deep(product, serial)
            entities = (
                map_settings_screen_to_entities(screen, product, serial)
                if screen is not None
                else []
            )
            # Аудио-эквалайзер сервер отдаёт в дереве не для всех прошивок, хотя
            # запись поддерживается. Если узла нет, а колонка его поддерживает —
            # синтезируем набор с известной структурой, перенося полосы с прошлого
            # опроса (реального read у канала нет, состояние optimistic).
            has_eq = any(e.eq_group for e in entities)
            if not has_eq and product_supports_equalizer(product):
                entities.extend(self._synthetic_equalizer_entities(product, serial))
            if screen is None and not entities:
                continue
            new_entities[serial] = entities
        self.staros_settings_entities = new_entities

    def _synthetic_equalizer_entities(self, product: str, serial: str) -> list[StarosSettingEntity]:
        """Синтетический эквалайзер, сохраняя полосы/enabled с прошлого опроса."""
        prev = self.staros_settings_entities.get(serial, [])
        # A previous manual edit or a restore is more accurate than reconstructing
        # the user's curve from the currently displayed factory preset.
        known = [s for s in prev if s.product == product and s.eq_group == "equalizer"]
        if any(s.eq_user_bands for s in known):
            return known
        bands: list[float] = []
        enabled = True
        for e in sorted(
            (x for x in prev if x.eq_role == "band" and x.eq_band_index is not None),
            key=lambda x: x.eq_band_index,
        ):
            bands.append(_as_float(e.state))
        for e in prev:
            if e.eq_role == "enabled":
                enabled = e.state == STATE_ON
        return build_synthetic_equalizer(
            product,
            serial,
            enabled=enabled,
            bands=bands or None,
        )

    async def async_set_staros_setting(
        self,
        serial: str,
        product: str,
        node_id: str,
        node_type: str,
        value: Any,
    ) -> None:
        """Записать одну настройку колонки + optimistic update.

        Следующий poll подтвердит реальное состояние. HA-value приводится к
        wire-типу через `build_staros_value`.
        """
        if self._staros_api is None:
            return
        # Эквалайзер — особый случай: запись любой из его сущностей (enabled /
        # пресет / полоса) шлёт весь объект целиком, собранный из текущих
        # состояний набора.
        if node_type == "EQUALIZER":
            # Every edit rewrites the full curve. Build it after the previous edit commits.
            async with self._equalizer_lock:
                await self._write_staros_equalizer(serial, product, node_id, value)
            return
        await self._staros_api.set_setting(
            product, serial, node_id, node_type, build_staros_value(node_type, value)
        )
        self._staros_write_cooldown_until = time.time() + STAROS_WRITE_COOLDOWN_SEC
        entities = self.staros_settings_entities.get(serial)
        if entities:
            self.staros_settings_entities[serial] = [
                dataclasses.replace(ent, state=_optimistic_staros_state(ent.platform, value))
                if ent.node_id == node_id
                else ent
                for ent in entities
            ]
        self._async_apply_push_data(self.data)

    async def async_restore_staros_equalizer(
        self,
        serial: str,
        group: str,
        frequencies: list[int | None],
        levels: list[float],
        expected: list[float],
    ) -> None:
        """Restore one compatible personal curve, without any intermediate writes."""
        async with self._equalizer_lock:
            specs = [
                s for s in self.staros_settings_entities.get(serial, []) if s.eq_group == group
            ]
            selector = next((s for s in specs if s.eq_role == "preset"), None)
            bands = sorted(
                (s for s in specs if s.eq_role == "band"), key=lambda s: s.eq_band_index or 0
            )
            if (
                self._staros_api is None
                or selector is None
                or not levels
                or len(bands) != len(levels)
                or frequencies != [s.eq_frequency for s in bands]
                or tuple(expected) != (selector.eq_user_bands or tuple(s.state for s in bands))
            ):
                raise ValueError("Equalizer settings changed")
            if selector.product.lower() == "stereopair":
                parents = [uid for uid, dto in self.devices.items() if dto.serial_number == serial]
                if (
                    len(parents) != 1
                    or parents[0] not in self.stereo_pairs
                    or not self.stereo_pairs[parents[0]].pair_id
                ):
                    raise ValueError("Stereo pair changed")
            for index, (band, level) in enumerate(zip(bands, levels, strict=True)):
                low, high, step = band.min_value, band.max_value, band.step
                if (
                    band.eq_band_index != index
                    or isinstance(level, bool)
                    or not math.isfinite(level)
                    or low is None
                    or high is None
                    or not low <= level <= high
                    or not step
                    or step < 0
                    or not math.isclose((level - low) / step, round((level - low) / step))
                ):
                    raise ValueError("Invalid equalizer level")
            await self._write_staros_equalizer(
                serial, selector.product, selector.node_id, EQ_PRESET_MANUAL, restore=tuple(levels)
            )

    async def _write_staros_equalizer(
        self,
        serial: str,
        product: str,
        node_id: str,
        value: Any,
        *,
        restore: tuple[float, ...] | None = None,
    ) -> None:
        """Собрать полный объект эквалайзера из состояний набора + записать.

        Сервер принимает эквалайзер только целиком
        (``{enabled, activePreset, user:[полосы]}``), поэтому при изменении
        одной сущности читаем текущие состояния всех сущностей группы
        (``eq_group``), патчим изменённое поле и шлём объект.
        """
        if self._staros_api is None:
            return
        entities = self.staros_settings_entities.get(serial) or []
        changed = next((e for e in entities if e.node_id == node_id), None)
        if changed is None or changed.eq_group is None:
            return
        group = [e for e in entities if e.eq_group == changed.eq_group]

        enabled = False
        preset: str | None = None
        presets: dict[str, tuple[float, ...]] = {}
        user_bands: tuple[float, ...] | None = None
        bands: dict[int, float] = {}
        for e in group:
            if e.eq_role == "enabled":
                enabled = e.state == STATE_ON
            elif e.eq_role == "preset":
                preset = e.state
                presets = e.eq_presets or {}
                user_bands = e.eq_user_bands
            elif e.eq_role == "band" and e.eq_band_index is not None:
                bands[e.eq_band_index] = _as_float(e.state)

        if changed.eq_role == "enabled":
            enabled = bool(value)
        elif changed.eq_role == "preset":
            preset = str(value)
            if preset == EQ_PRESET_MANUAL:
                if restore is not None:
                    user_bands = restore
                preset_bands = user_bands
            else:
                preset_bands = presets.get(preset) or equalizer_preset_bands(preset)
            if preset_bands is not None:
                for i in list(bands):
                    if i < len(preset_bands):
                        bands[i] = preset_bands[i]
        elif changed.eq_role == "band" and changed.eq_band_index is not None:
            bands[changed.eq_band_index] = _as_float(value)
            # Ручная правка полосы сбрасывает пресет в пользовательский режим.
            preset = EQ_PRESET_MANUAL

        # A manual edit starts from the displayed curve. Switching presets or
        # toggling EQ must send the stored personal curve back unchanged.
        displayed = tuple(bands[i] for i in sorted(bands))
        if changed.eq_role == "band":
            user_bands = displayed
        # На сервер пресет уходит как строковый ключ; «Вручную» → "user".
        server_preset = "user" if preset in (None, EQ_PRESET_MANUAL) else preset
        body: dict[str, Any] = {
            "enabled": enabled,
            "activePreset": server_preset,
            "user": list(user_bands if user_bands is not None else displayed),
        }
        await self._staros_api.set_setting(product, serial, changed.eq_group, "EQUALIZER", body)
        self._staros_write_cooldown_until = time.time() + STAROS_WRITE_COOLDOWN_SEC

        # Optimistic-патч всего набора: сервер применяет эквалайзер целиком,
        # поэтому и локально обновляем все сущности группы (enabled/пресет/полосы),
        # а не только изменённую. Иначе, например, выбор пресета менял бы селект,
        # но полосы оставались бы старыми до следующего опроса (час).
        display_preset = preset if preset is not None else EQ_PRESET_MANUAL
        eq_enabled_state = STATE_ON if enabled else STATE_OFF

        def _patched(e: StarosSettingEntity) -> StarosSettingEntity:
            if e.eq_group != changed.eq_group:
                return e
            if e.eq_role == "enabled":
                return dataclasses.replace(e, state=eq_enabled_state)
            if e.eq_role == "preset":
                return dataclasses.replace(e, state=display_preset, eq_user_bands=user_bands)
            if e.eq_role == "band" and e.eq_band_index in bands:
                return dataclasses.replace(e, state=bands[e.eq_band_index])
            return e

        self.staros_settings_entities[serial] = [_patched(e) for e in entities]
        self._async_apply_push_data(self.data)

    def has_staros_settings(self) -> bool:
        """Доступен ли домен настроек колонок (есть рабочий api)."""
        return self._staros_api is not None

    def staros_speaker_present(self) -> bool:
        """Есть ли среди устройств колонка Сбера.

        Определяется по существующей классификации категорий
        (``sber_speaker``), плюс по продукту устройств канала настроек.
        """
        from .sbermap import resolve_device_category

        for dto in self.state_cache.get_all_devices().values():
            if resolve_device_category(dto) == "sber_speaker":
                return True
        prefixes = ("sberboom", "sberbox", "starbox")
        for dev in self.staros_devices:
            product = (dev.product or "").lower()
            if product.startswith(prefixes):
                return True
        return False

    async def async_set_at_home(self, value: bool, home_id: str) -> None:
        """Записать переменную at_home конкретного дома + optimistic update."""
        api = self._scenario_api()
        await api.set_at_home(value, home_id)
        # Optimistic — следующий poll подтвердит.
        self.at_home = {**self.at_home, home_id: value}
        self._async_apply_push_data(self.data or {})

    def rebuild_caches_and_notify(self) -> None:
        """Публичный hook для entities после optimistic patch.

        Пересобирает `self.entities` из ТЕКУЩЕГО state_cache (с patched
        desired_state) и рассылает update подписчикам.

        **НЕ вызывает** `_rebuild_dto_caches` (который reload'ит state_cache
        из кэшированного tree) — это бы стёрло свежий optimistic patch и
        привело к UI flicker (ON → OFF → ON, яркость скачет). Fresh reload
        из tree происходит только в `_async_update_data` после реального
        polling refresh, когда tree уже обновлён.
        """
        self._rebuild_entities_from_state_cache()
        self._async_apply_push_data(self._derive_data())

    async def async_send_device_state(
        self,
        device_id: str,
        attrs: list[AttributeValueDto],
    ) -> None:
        """Отправить команду через aiosber с 1 retry на NetworkError.

        Один проброшенный network glitch — норма (Sber gateway периодически
        режет соединение). Поэтому делаем один retry с задержкой
        `COMMAND_RETRY_DELAY` (как раньше делал `HomeAPI.set_device_state`).

        Auth/Api/RateLimit ошибки летят дальше неизменно — caller обработает
        и смапит в ConfigEntryAuthFailed/etc.

        Optimistic patch state_cache.desired_state делает сам DeviceService.
        """
        from .aiosber.exceptions import NetworkError

        try:
            await self.client.device_service.set_state(device_id, attrs)
        except NetworkError:
            LOGGER.debug("Command failed for %s, retrying in %ss", device_id, COMMAND_RETRY_DELAY)
            await asyncio.sleep(COMMAND_RETRY_DELAY)
            await self.client.device_service.set_state(device_id, attrs)

    @property
    def enabled_device_uids(self) -> set[str] | None:
        """Сохранённый выбор КАК ЕСТЬ, без сопоставления с текущим кэшем.

        Новый ключ — источник истины, старый читается как запасной: установка
        могла ещё не мигрировать, либо пользователь откатывался на предыдущую
        версию интеграции и та писала выбор по-своему.

        ``None`` означает «выбор не настроен» — так живут установки, которым
        показывалось всё. Превращать это молчанием в пустой выбор нельзя.
        """
        if self.config_entry is None:
            return None
        options = self.config_entry.options
        if CONF_ENABLED_DEVICE_UIDS in options:
            return set(options[CONF_ENABLED_DEVICE_UIDS])
        if CONF_ENABLED_DEVICE_IDS in options:
            return set(options[CONF_ENABLED_DEVICE_IDS])
        return None

    @property
    def enabled_device_ids(self) -> set[str] | None:
        """Выбранные устройства в виде ТЕКУЩИХ ключей кэша.

        Контракт для платформ не изменился, изменился способ получения. Раньше
        сохранённые значения сравнивались с ключами кэша напрямую, а значит
        переставали совпадать, как только облако выдавало устройству новый id
        (например, после переподключения). Теперь сопоставление идёт по любому
        известному идентификатору устройства, поэтому переживает и смену id, и
        старый формат хранения.

        Результат мемоизируется: свойство читается на каждом push, а разбор —
        полный проход по кэшу. Ключ мемоизации включает ревизию набора
        устройств, поэтому не протухает и не пересчитывается на точечных
        патчах состояния.
        """
        stored = self.enabled_device_uids
        if stored is None:
            return None

        cache = self.state_cache
        revision = getattr(cache, "devices_revision", None)
        memo_key = (revision, frozenset(stored))
        memo = getattr(self, "_enabled_memo", None)
        if memo is not None and memo[0] == memo_key:
            return memo[1]

        resolved = resolve_enabled_ids(cache.get_all_devices(), stored)
        self._enabled_memo = (memo_key, resolved)
        return resolved

    async def async_enable_device(self, cloud_id: str) -> None:
        """Отметить устройство выбранным.

        Точечное добавление, а не перезапись всего списка: в сохранённом наборе
        могут лежать ключи устройств, которых сейчас нет в выдаче (офлайн,
        другой дом), и перезапись вычеркнула бы их молча.
        """
        stored = self.enabled_device_uids
        base = set(stored) if stored is not None else set(self.devices.keys())
        await self._async_persist_selection(base | {cloud_id}, removed_keys=set())

    async def async_disable_device(self, cloud_id: str) -> None:
        """Снять отметку с устройства."""
        stored = self.enabled_device_uids
        base = set(stored) if stored is not None else set(self.devices.keys())
        keys = device_match_keys(self.state_cache.get_device(cloud_id), cloud_id)
        await self._async_persist_selection(base - keys, removed_keys=base & keys)

    async def async_set_enabled_device_ids(self, device_ids: list[str]) -> None:
        """Задать выбор целиком (команда панели «сохранить список»).

        Значения, которые сейчас ни с чем не сопоставляются, сохраняются: иначе
        одно сохранение списка при недоступном облаке стёрло бы выбор
        отсутствующих в выдаче устройств.
        """
        stored = self.enabled_device_uids or set()
        requested = set(device_ids)
        resolved_now = self.enabled_device_ids or set()

        unresolvable = {
            key
            for key in stored
            if not any(key in device_match_keys(dto, did) for did, dto in self.devices.items())
        }
        removed_keys = {
            key
            for did in resolved_now - requested
            for key in device_match_keys(self.devices.get(did), did)
        } & stored

        await self._async_persist_selection(requested | unresolvable, removed_keys=removed_keys)

    async def async_import_selection(self, stored_keys: list[str]) -> None:
        """Заменить выбор ключами из импортированного файла конфигурации.

        Ключи стабильные (серийные номера), поэтому сопоставление с текущей
        выдачей не нужно: несопоставленные сохраняются, как и при обычном
        сохранении выбора. Всё, что было выбрано и в файл не попало, снимается.

        Args:
            stored_keys: ``enabled_device_uids`` из экспортированного файла.
        """
        current = set(self.enabled_device_uids or set())
        new = set(stored_keys)
        await self._async_persist_selection(new, removed_keys=current - new)

    async def _async_persist_selection(
        self, new_stored: set[str], *, removed_keys: set[str]
    ) -> None:
        """Записать выбор в options и убрать отвязанные устройства из реестра.

        Пишется сразу три значения. Стабильные ключи — источник истины. Зеркало
        из текущих облачных id нужно на случай отката интеграции на предыдущую
        версию: та прочитает привычный ей ключ и продолжит работать. Копия
        зеркала позволяет позже отличить нашу запись от чужой.
        """
        devices = self.devices
        stored_uids = to_uids(devices, new_stored)
        mirror = sorted(resolve_enabled_ids(devices, stored_uids) or set())

        new_options = {
            **self.config_entry.options,
            CONF_ENABLED_DEVICE_UIDS: stored_uids,
            CONF_ENABLED_DEVICE_IDS: mirror,
            CONF_SELECTION_MIRROR: mirror,
            CONF_SELECTION_SCHEMA: SELECTION_SCHEMA_VERSION,
        }
        removed_ids = set(removed_keys)

        # Обновляем snapshot ПЕРЕД update_entry, чтобы update_listener
        # (`_async_entry_updated`) увидел prev == current и пропустил
        # свой async-reload. Reload мы сделаем inline ниже и await'им —
        # так WS-caller дождётся завершения, и сразу после toggle_device
        # модалка увидит актуальное состояние (раньше между ответом WS и
        # завершением listener-reload был race → get_devices бросал
        # "Integration not loaded").
        self.hass.data[entry_data_key(ENTRY_DATA_OPTIONS, self.config_entry.entry_id)] = dict(
            new_options
        )
        self.hass.config_entries.async_update_entry(self.config_entry, options=new_options)

        # Cleanup device_registry для отвязанных устройств — HA каскадно
        # удалит entities. Логика в registry_maintenance (SOLID-вынос).
        remove_unlinked_devices(
            self.hass,
            self.state_cache,
            removed_ids,
            self.config_entry.entry_id,
            getattr(self, "stereo_bindings", {}),
        )

        # Обновляем in-memory фильтр coordinator (до reload). Здесь
        # state_cache не трогаем — только entities фильтруются иначе.
        self._rebuild_entities_from_state_cache()
        self._async_apply_push_data(self._derive_data())

        # Inline reload — чтобы WS-caller (toggle_device) возвращался
        # уже с loaded-интеграцией, без race с update_listener'ом.
        await self.hass.config_entries.async_reload(self.config_entry.entry_id)

    # ------------------------------------------------------------------
    # WebSocket integration — real-time push updates
    # ------------------------------------------------------------------
    def _start_ws_task(self) -> None:
        """Запустить WebSocket subscription task в background."""
        try:
            self._ws_task = self.hass.async_create_background_task(
                self._run_ws(),
                name=f"{DOMAIN}_ws_subscriber",
            )
            LOGGER.debug("WebSocket subscription task scheduled")
        except Exception:  # pragma: no cover — defensive
            LOGGER.exception("Failed to schedule WS task — polling-only mode")
        self.intent_dispatcher.start_poller()

    async def _run_ws(self) -> None:
        """Создать WebSocketClient и крутить его infinite reconnect loop."""
        auth = self._auth_manager

        session = async_get_clientsession(self.hass)
        ssl_ctx = await async_init_ssl(self.hass)
        factory = make_aiohttp_factory(session, ssl_context=ssl_ctx)
        router = TopicRouter()
        # Первичные handlers — DTO-aware, делают patch state_cache / fire event.
        router.on(Topic.DEVICE_STATE, self._on_ws_device_state)
        router.on(Topic.DEVMAN_EVENT, self._on_ws_devman_event)
        router.on(Topic.GROUP_STATE, self._on_ws_group_state)
        # Phase 10: voice-intent dispatch — Sber пушит UPDATE_WIDGETS
        # каждый раз когда любой scenario срабатывает (включая голосовые).
        # Handler делает throttled fetch /scenario/v2/event и fire'ит
        # sberhome_intent HA event для каждого нового события.
        router.on(Topic.SCENARIO_WIDGETS, self._on_ws_scenario_widgets)
        router.on(Topic.SCENARIO_HOME_CHANGE_VARIABLE, self._on_ws_home_variable)
        # Всепоглощающий handler — логирует ВСЕ остальные topic'и, которые
        # не имеют специальной обработки (OTA, LAUNCHER_WIDGETS,
        # SCENARIO_HOME_CHANGE_VARIABLE, HOME_TRANSFER).
        # Пользователь видит их в панели, может скопировать JSON для
        # багрепорта, и мы не теряем новые типы сообщений с обновлением Sber API.
        for topic in Topic:
            if topic not in {
                Topic.DEVICE_STATE,
                Topic.DEVMAN_EVENT,
                Topic.GROUP_STATE,
                Topic.SCENARIO_WIDGETS,
                Topic.SCENARIO_HOME_CHANGE_VARIABLE,
            }:
                router.on(topic, self._on_ws_other_topic)

        # Subscriptions к Sber WS — этот список передаётся серверу при
        # handshake. Сценарии-голосовые работают только если SCENARIO_WIDGETS
        # включён (Sber пушит UPDATE_WIDGETS только subscribed клиентам).
        self._ws_client = WebSocketClient(
            auth=auth,
            callback=router,
            factory=factory,
            topics=(
                "DEVICE_STATE",
                "DEVMAN_EVENT",
                "GROUP_STATE",
                "SCENARIO_WIDGETS",
                "SCENARIO_HOME_CHANGE_VARIABLE",
            ),
            connection_listener=self._on_ws_connection_change,
        )
        try:
            await self._ws_client.run()
        except asyncio.CancelledError:
            raise
        except Exception as err:
            LOGGER.debug("WebSocket loop terminated", exc_info=True)
            self._on_ws_connection_change(False, err)
        finally:
            # Сбрасываем клиент на None, чтобы `ws_connected` property не
            # показывал stale `is_connected` мёртвого клиента. Следующий
            # polling tick проверит `_ws_task.done()` и создаст новый.
            self._ws_client = None
            # Возвращаем короткий polling interval — WS offline, надо
            # опрашивать state чаще. Adaptive: 10 мин → 30 сек (default).
            # Триггерим immediate refresh чтобы не ждать следующего тика.
            self.update_interval = self._user_update_interval
            with contextlib.suppress(Exception):
                self.hass.async_create_task(self.async_request_refresh())

    def _on_ws_connection_change(self, connected: bool, err: BaseException | None) -> None:
        """Одна запись в журнал при потере WebSocket-соединения и одна при возврате.

        Клиент WebSocket сообщает о каждой попытке подключения. Первый сбой
        после рабочего соединения (или после запуска) пишется предупреждением,
        следующие — debug, пока соединение не вернётся; возвращение — одна
        запись INFO. Неожиданная ошибка (не ``SberError``) пишется с
        трассировкой: это скорее дефект, чем сбой сети.

        Args:
            connected: True — handshake прошёл; False — соединение не удалось
                установить или оно оборвалось с ошибкой.
            err: Ошибка соединения при ``connected=False``.
        """
        if connected:
            if self._ws_unavailable_logged:
                self._ws_unavailable_logged = False
                LOGGER.info("WebSocket-соединение с облаком Сбера восстановлено")
            return
        if self._ws_unavailable_logged:
            LOGGER.debug("WebSocket-соединение с облаком Сбера всё ещё недоступно: %s", err)
            return
        self._ws_unavailable_logged = True
        LOGGER.warning(
            "WebSocket-соединение с облаком Сбера недоступно, изменения устройств "
            "приходят только опросом: %s",
            err,
            exc_info=err if err is not None and not isinstance(err, CoreSberError) else None,
        )

    @property
    def last_ws_message_at(self) -> float | None:
        """Timestamp последнего WS/command сообщения (panel/diagnostics)."""
        return self.ws_devtools.last_message_at

    @property
    def ws_message_count(self) -> int:
        """Счётчик WS/command сообщений (panel/diagnostics)."""
        return self.ws_devtools.message_count

    def _record_ws_message(
        self,
        *,
        topic: str,
        device_id: str | None,
        payload: Any,
        direction: str = "in",
    ) -> None:
        """Delegate → WsDevToolsRecorder.record (SOLID-вынос)."""
        if direction == "in" and (injected := _INJECT_DIRECTION.get()) is not None:
            # The topic handler logs an injected message itself — tint it.
            direction = injected
        self.ws_devtools.record(
            topic=topic,
            device_id=device_id,
            payload=payload,
            direction=direction,
        )

    async def async_inject_ws_message(
        self,
        payload: dict[str, Any],
        *,
        mark_replay: bool = True,
    ) -> dict[str, Any]:
        """Feed a synthetic WS payload into the coordinator dispatch pipeline.

        Used by DevTools Replay / Inject: takes a raw ``SocketMessageDto``-shaped
        dict (exactly what the WS transport normally delivers) and runs it
        through the same handlers that real traffic hits —
        ``_on_ws_device_state`` / ``_on_ws_devman_event`` / ``_on_ws_group_state``
        / ``_on_ws_other_topic`` — without touching the broker.  Works offline;
        the state_cache, entities cache, state_diff collector and dispatcher
        signals all see the injected message indistinguishably from a real one
        (except for the ``direction="replay"`` marker in the WS message log,
        which the UI uses to tint synthetic rows).

        Args:
            payload: Raw SocketMessageDto-shaped dict (with exactly one of
                ``state`` / ``event`` / ``group_state`` / etc. populated).
            mark_replay: When True (default), the WS message log records
                ``direction="replay"`` instead of ``"in"`` so the UI can
                visually distinguish synthetic traffic.  Set False to make
                the injection indistinguishable from real WS traffic (e.g.
                reproducing a bug for a screenshot).

        Returns:
            Dict with ``{"topic": str, "handled": bool, "device_id": str|None}``.
            ``handled`` is False only when the payload has no recognisable
            topic (empty or malformed).
        """
        # Из dict разбор всегда даёт объект; без распознанных полей у него нет
        # темы, и ниже это отражается как ``handled=False``.
        msg = SocketMessageDto.from_dict(payload) or SocketMessageDto()
        topic = msg.topic
        device_id = msg.target_device_id
        direction = "replay" if mark_replay else "in"

        if topic is None:
            # No handler will log it — record here so the user sees the attempt.
            self._record_ws_message(
                topic="INJECT", device_id=device_id, payload=payload, direction=direction
            )
            return {"topic": None, "handled": False, "device_id": device_id}

        # Dispatch to the same handlers the real WS pipeline uses. Single
        # source of truth — adding a new topic handler в `_run_ws()` →
        # просто добавить запись в этот dict, не дублируя if/elif.
        topic_handlers = {
            Topic.DEVICE_STATE: self._on_ws_device_state,
            Topic.DEVMAN_EVENT: self._on_ws_devman_event,
            Topic.GROUP_STATE: self._on_ws_group_state,
            Topic.SCENARIO_WIDGETS: self._on_ws_scenario_widgets,
            Topic.SCENARIO_HOME_CHANGE_VARIABLE: self._on_ws_home_variable,
        }
        handler = topic_handlers.get(topic, self._on_ws_other_topic)
        # The handler logs the message itself; tint that row as synthetic.
        token = _INJECT_DIRECTION.set(direction)
        try:
            await handler(msg)
        finally:
            _INJECT_DIRECTION.reset(token)

        return {
            "topic": topic.value,
            "handled": True,
            "device_id": device_id,
        }

    @callback
    def async_start_command_sweep(self) -> CALLBACK_TYPE:
        """Start closing timed-out DevTools commands on a timer.

        Returns:
            Callback that stops the timer; pass it to ``entry.async_on_unload``.
        """
        return async_track_time_interval(
            self.hass,
            self._sweep_commands,
            COMMAND_SWEEP_INTERVAL,
            name="sberhome command sweep",
            cancel_on_shutdown=True,
        )

    @callback
    def _sweep_commands(self, _now: Any) -> None:
        """Timer tick: close commands pending beyond the tracker timeout."""
        self.command_tracker.sweep()

    def record_command(self, device_id: str, state: list[dict[str, Any]]) -> None:
        """Записать исходящую команду в ring buffer.

        Вызывается из `entity._async_send_attrs` после `set_device_state`,
        чтобы пользователь видел свои команды рядом с входящими push'ами
        (correlation debug: изменение состояния ↔ его источник).
        """
        self._record_ws_message(
            topic="COMMAND",
            device_id=device_id,
            payload={"desired_state": state},
            direction="out",
        )

    async def _on_ws_device_state(self, msg: SocketMessageDto) -> None:
        """Push DEVICE_STATE → точечный patch DTO + entities + notify (PR #11).

        Если в payload есть device_id — точечный patch через
        `sbermap.apply_reported_state` без HTTP. Если device_id отсутствует или
        устройство ещё не загружено — fallback на полный refresh.
        """
        if msg.state is None or not msg.state.reported_state:
            return

        device_id = msg.state.device_id or msg.target_device_id
        LOGGER.debug(
            "WS DEVICE_STATE for %s with %d attrs at %s",
            device_id or "<unknown>",
            len(msg.state.reported_state),
            msg.state.timestamp,
        )
        # Полный state.to_dict() в payload — user видит в панели все
        # attributes со значениями (не только keys) и может скопировать
        # JSON в багрепорт.
        self._record_ws_message(
            topic="DEVICE_STATE",
            device_id=device_id,
            payload=msg.state.to_dict() if msg.state else None,
        )

        # DevTools #1 state-diff: record the delta vs the previous push
        # for this device.  Empty deltas (identical-to-prior) are dropped
        # inside the collector.  Guard against any collector-side errors
        # so a DevTools bug can never break inbound state propagation.
        if device_id is not None:
            try:
                reported_dicts = [a.to_dict() for a in msg.state.reported_state]
                self.diff_collector.update(
                    device_id,
                    reported_dicts,
                    source="inject" if _INJECT_DIRECTION.get() == "replay" else "ws_push",
                    topic="DEVICE_STATE",
                )
                # DevTools #4 command tracker: close out any pending
                # outbound commands whose keys now match reported_state.
                self.command_tracker.observe_reported_state(device_id, reported_dicts)
                # DevTools #5 schema validator: flag unknown attr keys
                # or malformed type/value pairs in this snapshot.
                self.validation_collector.observe_reported_state(device_id, reported_dicts)
            except Exception:  # pragma: no cover — defence in depth
                LOGGER.exception("DevTools hooks failed for %s", device_id)

        if device_id is None or self.state_cache.get_device(device_id) is None:
            self.hass.async_create_task(self.async_request_refresh())
            return

        new_dto = self.state_cache.patch_device_state(device_id, msg.state.reported_state)
        pairs = getattr(self, "stereo_pairs", {})
        if new_dto and (device_id in pairs or new_dto.parent_id in pairs):
            # A hidden child can change the topology of a selected parent.
            self._rebuild_entities_from_state_cache()
            self._async_apply_push_data(self._derive_data())
            self._maybe_trigger_staros_from_push(new_dto)
            return
        if new_dto is not None:
            self.entities[device_id] = map_device_to_entities(new_dto)
        # Инкрементальный patch `coordinator.data` вместо `_derive_data()` —
        # последний пересоздаёт dict со всеми устройствами (O(N) на каждое
        # WS сообщение, и при сотнях устройств это заметная нагрузка на
        # каждый push). Тут мы точно знаем что изменилось — только этот
        # device_id.
        enabled = self.enabled_device_ids
        if enabled is None or device_id in enabled:
            patched_data: dict[str, Any] = dict(self.data) if self.data else {}
            if new_dto is not None:
                patched_data[device_id] = new_dto.to_dict()
            self._async_apply_push_data(patched_data)
        elif new_dto is not None and any(
            (group := self.state_cache.get_all_groups().get(group_id)) is not None
            and group.group_type == "GROUP"
            for group_id in new_dto.group_ids or []
        ):
            # A hidden device still contributes to its Sber group aggregate.
            self._async_apply_push_data(self.data or {})

        # Колонка прислала push — вероятно, пользователь поменял что-то в
        # приложении Сбера. Режимы (детский/возрастной и т.п.) зеркалятся в
        # gateway, а вот их представление в канале /v18 (и связанные настройки)
        # нужно перечитать. Форсируем staros-опрос, но не чаще троттла.
        if new_dto is not None:
            self._maybe_trigger_staros_from_push(new_dto)

    def _maybe_trigger_staros_from_push(self, dto: DeviceDto) -> None:
        """Если push пришёл от колонки — форсировать перечитку /v18 (throttled)."""
        if self._staros_api is None:
            return
        from .sbermap import resolve_device_category

        if resolve_device_category(dto) != "sber_speaker":
            return
        now = time.time()
        if (
            self._staros_ws_trigger_at is not None
            and now - self._staros_ws_trigger_at < STAROS_WS_TRIGGER_MIN_INTERVAL_SEC
        ):
            return
        self._staros_ws_trigger_at = now
        self.hass.async_create_task(self.async_refresh_staros(respect_cooldown=True))

    async def _on_ws_group_state(self, msg: SocketMessageDto) -> None:
        """GROUP_STATE → полный refresh для обновления tree/room mapping.

        Также дёргает async_update_listeners — SberGroupSwitch entities
        пересчитают агрегацию из state_cache (который патчится через
        обычный DEVICE_STATE flow для каждого device группы) без ожидания
        следующего polling tick.
        """
        group_id = msg.target_device_id
        LOGGER.debug("WS GROUP_STATE for %s", group_id)
        self._record_ws_message(
            topic="GROUP_STATE",
            device_id=group_id,
            payload=msg.group_state.to_dict() if msg.group_state else None,
        )
        # Group changes can affect room↔device mapping — trigger full refresh.
        self.hass.async_create_task(self.async_request_refresh())
        # Triggers SberGroupSwitch (и другие group-aware entities) пересчитать
        # агрегацию немедленно — refresh выше отработает асинхронно, но листенерам
        # нужен сигнал прямо сейчас.
        self.async_update_listeners()

    async def _on_ws_scenario_widgets(self, msg: SocketMessageDto) -> None:
        """Phase 10: voice-intent dispatcher (перепроектировано для issue #35).

        Sber пушит ``scenario_widgets.UPDATE_WIDGETS`` каждый раз когда
        какой-либо сценарий срабатывает (включая голосовые), парами по
        ~100ms. Payload минимальный (`{"type": "UPDATE_WIDGETS"}`) — без
        scenario_id, нужно резолвить через event log.

        Coalesce-flag pattern (v5.10.8): любой push ставит
        ``_intent_dispatch_pending = True``. Если worker task не запущен —
        стартуем его. Если запущен — он сам увидит pending флаг и сделает
        ещё одну итерацию после текущей. Так гарантируется, что distinct
        commands, приходящие пока идёт dispatch предыдущей, никогда не
        теряются (раньше через asyncio.Lock их сbrasывало).
        """
        topic_name = msg.topic.value if msg.topic else "scenario_widgets"
        # DEBUG-маркер (issue #35): по логу пользователя видно, дошёл ли
        # WS push вообще. Fired event без этой строки в пределах ~1 сек
        # до него = событие доставил safety-net poller, а не WS.
        LOGGER.debug("scenario_widgets push received (device_id=%s)", msg.target_device_id)
        self._record_ws_message(
            topic=topic_name,
            device_id=msg.target_device_id,
            payload=msg.to_dict(),
        )

        self.intent_dispatcher.request_dispatch(source="ws-push")

    async def _on_ws_home_variable(self, msg: SocketMessageDto) -> None:
        """A variable push invalidates the cache; the API resolves its homes and value."""
        self._record_ws_message(
            topic="SCENARIO_HOME_CHANGE_VARIABLE", device_id=None, payload=msg.to_dict()
        )
        if msg.scenario_home_change_variable is None or getattr(
            self, "_home_variable_refresh_shutdown", False
        ):
            return
        self._home_variable_refresh_pending = True
        if getattr(self, "_home_variable_refresh_task", None) is None:
            self._home_variable_refresh_task = self.hass.async_create_task(
                self._async_home_variable_refresh(),
                "sberhome home variable refresh",
                eager_start=False,
            )

    async def _async_home_variable_refresh(self) -> None:
        try:
            while self._home_variable_refresh_pending:
                self._home_variable_refresh_pending = False
                try:
                    await self.async_refresh_scenarios()
                except Exception as err:
                    LOGGER.warning("Home variable refresh failed; polling remains enabled: %s", err)
        finally:
            self._home_variable_refresh_task = None

    async def _on_ws_other_topic(self, msg: SocketMessageDto) -> None:
        """Логирование для topic'ов без специальной обработки.

        Покрывает INVENTORY_OTA, SCENARIO_HOME_CHANGE_VARIABLE,
        LAUNCHER_WIDGETS, HOME_TRANSFER. В панели пользователь видит, что
        эти события вообще приходят — для исследования Sber API поведения.
        """
        topic_name = msg.topic.value if msg.topic else "UNKNOWN"
        LOGGER.debug("WS %s received: %s", topic_name, msg)
        self._record_ws_message(
            topic=topic_name,
            device_id=msg.target_device_id,
            payload=msg.to_dict(),
        )

    async def _on_ws_devman_event(self, msg: SocketMessageDto) -> None:
        """DEVMAN_EVENT — записать в журнал DevTools.

        Сущностям событие не передаётся: в ``DevmanDto`` нет ключа атрибута и
        значения (только ``type``/``device_id``/``device``/``group``), так что
        сопоставить его с кнопкой нечем. Нажатия кнопок приходят в
        ``reported_state`` через DEVICE_STATE и обрабатываются event-сущностями
        при обновлении координатора.
        """
        device_id = msg.target_device_id
        LOGGER.debug("WS DEVMAN_EVENT for %s: %s", device_id, msg.event)
        if msg.event is None:
            return
        self._record_ws_message(
            topic="DEVMAN_EVENT",
            device_id=device_id,
            payload=msg.event.to_dict(),
        )

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    async def async_shutdown(self) -> None:
        """Close API clients and stop WS task on shutdown.

        Idempotent: HA calls it again from ``entry.async_on_unload`` after
        ``async_unload_entry`` or an aborted setup has already stopped
        everything.
        """
        await super().async_shutdown()
        self._home_variable_refresh_shutdown = True
        variable_task = getattr(self, "_home_variable_refresh_task", None)
        self._home_variable_refresh_task = None
        self._home_variable_refresh_pending = False
        if variable_task is not None:
            variable_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await variable_task
        ws_client, self._ws_client = self._ws_client, None
        if ws_client is not None:
            with contextlib.suppress(Exception):
                await ws_client.stop()
        ws_task, self._ws_task = self._ws_task, None
        if ws_task is not None:
            ws_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await ws_task
        if (voice := getattr(self, "voice_service", None)) is not None:
            await voice.async_close()
        if self.audio is not None:
            await self.audio.async_close()
        await self.intent_dispatcher.async_shutdown()
        # SberAPI.aclose no-op при DI (owns_http=False). Shared http
        # закрываем здесь — один раз, с contextlib на случай двойного вызова.
        # SberClient.aclose НЕ зовём чтобы избежать double-close shared httpx.
        await self.sber_api.aclose()
        if self._shared_http is not None:
            with contextlib.suppress(RuntimeError):
                await self._shared_http.aclose()
            self._shared_http = None
