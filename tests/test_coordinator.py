"""Tests for the SberHome coordinator."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
from salute_client.exceptions import (
    AuthError,
    NetworkError,
    RateLimitError,
)
from salute_client.home import SocketMessageDto
from salute_client.home.auth import AuthManager
from salute_client.home.dto.devman import DevmanDto
from salute_client.home.dto.state import (
    AttributeValueDto,
    StateDto,
)
from salute_client.home.transport import HttpTransport

from custom_components.sberhome.const import PRUNE_MIN_CONSECUTIVE_MISSES
from custom_components.sberhome.coordinator import SberHomeCoordinator
from custom_components.sberhome.runtime.api import SberAPI


@pytest.fixture
def mock_sber_api():
    api = AsyncMock(spec=SberAPI)
    return api


@pytest.fixture
def mock_transport():
    """HttpTransport mock — coordinator его hold'ит после PR #6."""
    return AsyncMock(spec=HttpTransport)


@pytest.fixture
def mock_auth_manager():
    """AuthManager mock — для _run_ws handshake и panel-status."""
    return AsyncMock(spec=AuthManager)


@pytest.fixture
def mock_client(mock_devices):
    """SberClient mock для refresh-path."""
    from salute_client.home import SberClient
    from salute_client.home.dto.device import DeviceDto
    from salute_client.home.service.state_cache import StateCache

    client = AsyncMock(spec=SberClient)
    state = StateCache()
    # Pre-populate state_cache с DTO из mock_devices для read-path тестов.
    dto_devices = []
    for _did, raw in mock_devices.items():
        dto = DeviceDto.from_dict(raw)
        if dto is not None:
            dto_devices.append(dto)
    state.update_from_flat(homes=[], rooms=[], groups=[], devices=dto_devices)
    client.state = state
    client.device_service = MagicMock()
    client.device_service.refresh = AsyncMock()
    return client


@pytest.fixture
def mock_hass():
    """Create a minimal mock HomeAssistant instance."""
    hass = MagicMock()
    hass.data = {}
    hass.loop = AsyncMock()
    # This fixture records scheduled refreshes without running an HA event loop.
    hass.async_create_task.side_effect = lambda coro: coro.close()
    return hass


@pytest.fixture
def coordinator(
    mock_hass,
    mock_config_entry,
    mock_sber_api,
    mock_transport,
    mock_auth_manager,
    mock_client,
):
    from datetime import timedelta

    coord = SberHomeCoordinator.__new__(SberHomeCoordinator)
    coord.sber_api = mock_sber_api
    coord._transport = mock_transport
    coord._auth_manager = mock_auth_manager
    coord._client = mock_client
    coord.hass = mock_hass
    coord.logger = MagicMock()
    coord.name = "sberhome"
    coord.update_interval = timedelta(seconds=30)
    coord._user_update_interval = timedelta(seconds=30)
    coord.config_entry = mock_config_entry
    coord._listeners = {}
    coord.data = None
    coord.last_update_success = True
    coord._update_callback = None
    # WebSocket task attrs (added in PR #11). Mock _start_ws_task — иначе
    # async_create_background_task падает в MagicMock'нутом hass.
    # `.done()=False` имитирует running task — `_async_update_data` его не
    # рестартует (проверка `.done()` добавлена в 3.4.8 для фикса #6).
    coord._ws_task = MagicMock()
    coord._ws_task.done = MagicMock(return_value=False)
    coord._ws_client = None
    # StateCache + Mapped entity cache. shared между coordinator и client.
    coord.state_cache = mock_client.state
    coord.entities = {}
    # PR #11 stats для panel. WS-log живёт в WsDevToolsRecorder;
    # last_ws_message_at/ws_message_count — read-only properties поверх него.
    from custom_components.sberhome.monitoring.ws_devtools import WsDevToolsRecorder

    coord.last_polling_at = None
    coord.polling_count = 0
    coord.error_count = 0
    coord.ws_devtools = WsDevToolsRecorder(maxlen=100)
    coord._ws_log = coord.ws_devtools.log
    # Phase 4 (DevTools) — collectors are real objects so observe_*
    # calls don't blow up; mock would need spec'd interfaces.
    from custom_components.sberhome.monitoring.schema_validator import ValidationCollector
    from custom_components.sberhome.monitoring.state_diff import DiffCollector
    from custom_components.sberhome.runtime.command_tracker import CommandTracker

    coord.diff_collector = DiffCollector(maxlen=10)
    coord.command_tracker = CommandTracker(maxlen=10, command_timeout=10.0)
    coord.validation_collector = ValidationCollector(maxlen=10)
    # Sber scenarios + at_home (PR-feat/extended-api-coverage).
    # ThrottledPoll-объекты создаём явно (fixture идёт через __new__, минуя
    # __init__). disabled=True — skip фоновых poll'ов в unit-тестах.
    from custom_components.sberhome.runtime.polling import ThrottledPoll

    coord.scenarios = []
    coord.at_home = None
    coord._scenarios_poll = ThrottledPoll(300, "Scenario")
    coord._scenarios_poll.disabled = True
    coord.ota_upgrades = {}
    coord._ota_poll = ThrottledPoll(3600, "OTA")
    coord._ota_poll.disabled = True
    coord.discovery_info = {}
    coord._discover_poll = ThrottledPoll(3600, "Discovery")
    coord._discover_poll.disabled = True
    coord.indicator_colors = None
    coord._indicator_poll = ThrottledPoll(3600, "Indicator")
    coord._indicator_poll.disabled = True
    # Домен настроек колонок — по умолчанию отключён в unit-тестах.
    from custom_components.sberhome.runtime.staros import StarosSettings

    coord._staros = StarosSettings(None, on_change=MagicMock())
    coord._staros.poll.disabled = True
    coord._staros_ws_trigger_at = None
    # Voice-intent dispatcher — вынесен в intent_dispatcher.py (SOLID);
    # coordinator держит инстанс и делегирует, тесты dispatcher'а — в
    # tests/test_intent_dispatcher.py.
    coord.intent_dispatcher = MagicMock()
    return coord


async def test_pending_selection_survives_failed_migration_until_success(coordinator):
    coordinator.selection_migration_pending = True
    with patch(
        "custom_components.sberhome.devices.selection_migration.async_migrate_selection",
        side_effect=[NetworkError("lost"), False, True],
    ) as migrate:
        for pending in (True, True, False, False):
            assert isinstance(await coordinator._async_update_data(), dict)
            assert coordinator.selection_migration_pending is pending

    assert (
        migrate.await_args_list
        == [call(coordinator.hass, coordinator.config_entry, coordinator)] * 3
    )


async def test_command_retries_transient_client_network_error(coordinator, mock_client):
    from custom_components.sberhome.coordinator import COMMAND_RETRY_DELAY

    attrs = [AttributeValueDto(key="on_off", bool_value=True)]
    send = mock_client.device_service.set_state = AsyncMock(
        side_effect=[NetworkError("lost"), None]
    )
    with patch(
        "custom_components.sberhome.coordinator.asyncio.sleep", new_callable=AsyncMock
    ) as wait:
        await coordinator.async_send_device_state("device", attrs)

    wait.assert_awaited_once_with(COMMAND_RETRY_DELAY)
    assert send.await_args_list == [call("device", attrs), call("device", attrs)]


async def test_command_propagates_second_network_error(coordinator, mock_client, monkeypatch):
    monkeypatch.setattr("custom_components.sberhome.coordinator.COMMAND_RETRY_DELAY", 0)
    send = mock_client.device_service.set_state = AsyncMock(
        side_effect=[NetworkError("first"), NetworkError("second")]
    )
    with pytest.raises(NetworkError, match="second"):
        await coordinator.async_send_device_state(
            "device", [AttributeValueDto(key="on_off", bool_value=True)]
        )
    assert send.await_count == 2


async def test_command_does_not_retry_auth_error(coordinator, mock_client):
    send = mock_client.device_service.set_state = AsyncMock(side_effect=AuthError("expired"))
    attrs = [AttributeValueDto(key="on_off", bool_value=True)]
    with pytest.raises(AuthError, match="expired"):
        await coordinator.async_send_device_state("device", attrs)
    send.assert_awaited_once_with("device", attrs)


@pytest.mark.asyncio
async def test_update_data_success(coordinator, mock_client):
    """Test successful data update — через client.device_service.refresh."""
    result = await coordinator._async_update_data()
    mock_client.device_service.refresh.assert_awaited_once()
    # result is derived from state_cache (DTO.to_dict).
    assert isinstance(result, dict)


@pytest.mark.asyncio
async def test_update_data_auth_error(coordinator, mock_client):
    """Test auth error raises ConfigEntryAuthFailed."""
    mock_client.device_service.refresh.side_effect = AuthError("expired")
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()


@pytest.mark.asyncio
async def test_update_data_connection_error(coordinator, mock_client):
    """Test connection error raises UpdateFailed."""
    mock_client.device_service.refresh.side_effect = NetworkError("timeout")
    with pytest.raises(UpdateFailed) as exc:
        await coordinator._async_update_data()
    assert exc.value.retry_after is None


@pytest.mark.asyncio
async def test_update_data_rate_limited(coordinator, mock_client):
    """429 от облака откладывает следующий опрос на Retry-After."""
    mock_client.device_service.refresh.side_effect = RateLimitError(retry_after=120)
    assert not coordinator.rate_limited
    with pytest.raises(UpdateFailed) as exc:
        await coordinator._async_update_data()
    assert exc.value.retry_after == 120
    assert coordinator.consecutive_failures == 1
    assert coordinator.rate_limited


@pytest.mark.asyncio
async def test_async_setup(coordinator):
    """Test _async_setup runs without error."""
    await coordinator._async_setup()


@pytest.mark.asyncio
async def test_shutdown_closes_clients(coordinator, mock_sber_api):
    """Shutdown закрывает SberAPI. Shared http закрывается отдельно через
    _shared_http (см. coordinator.async_shutdown — full path)."""
    await coordinator.sber_api.aclose()
    mock_sber_api.aclose.assert_called_once()


# ----------------------------------------------------------------------
# WebSocket integration
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_on_ws_device_state_unknown_id_falls_back_to_refresh(coordinator):
    """device_id отсутствует → fallback на полный refresh (PR #11)."""
    msg = SocketMessageDto(
        state=StateDto(
            reported_state=[AttributeValueDto(key="on_off", bool_value=True)],
            timestamp="2026-04-15T00:00:00Z",
        ),
    )
    coordinator.state_cache._devices = {}  # empty — device unknown

    await coordinator._on_ws_device_state(msg)

    coordinator.hass.async_create_task.assert_called_once()


@pytest.mark.asyncio
async def test_hidden_member_push_updates_selected_stereo_parent(coordinator):
    from custom_components.sberhome.const import CONF_ENABLED_DEVICE_UIDS
    from tests.stereo_fixtures import DIGEST, member, populate

    populate(coordinator.state_cache)
    coordinator.config_entry.options = {CONF_ENABLED_DEVICE_UIDS: ["cloud-uuid"]}
    coordinator._rebuild_entities_from_state_cache()
    assert list(coordinator.entities) == ["P"]
    assert {e.unique_id for e in coordinator.entities["P"]} == {
        f"stereo_{DIGEST}_topology",
        f"stereo_{DIGEST}_online",
    }
    coordinator._async_apply_push_data = MagicMock()
    await coordinator._on_ws_device_state(
        SocketMessageDto(state=StateDto(device_id="R", reported_state=member().reported_state))
    )
    assert coordinator.stereo_pairs["P"].status == "conflict"
    assert coordinator.entities == {"P": []}
    coordinator._async_apply_push_data.assert_called_once()


@pytest.mark.asyncio
async def test_on_ws_device_state_direct_patch(coordinator):
    """device_id известен → точечный patch DTO + entities, БЕЗ refresh (PR #11)."""
    from salute_client.home.dto.device import DeviceDto
    from salute_client.home.dto.values import (
        AttributeValueType,
    )

    dto = DeviceDto(
        id="dev-1",
        image_set_type="cat_sensor_temp_humidity",
        reported_state=[
            AttributeValueDto(
                key="temperature",
                type=AttributeValueType.INTEGER,
                integer_value=200,
            ),
        ],
    )
    coordinator.state_cache._devices = {"dev-1": dto}
    coordinator.entities = {}
    coordinator._async_apply_push_data = MagicMock()

    msg = SocketMessageDto(
        state=StateDto(
            device_id="dev-1",
            reported_state=[
                AttributeValueDto(
                    key="temperature",
                    type=AttributeValueType.INTEGER,
                    integer_value=225,
                ),
            ],
        ),
    )
    await coordinator._on_ws_device_state(msg)

    # Refresh НЕ запрашивался (точечный patch)
    coordinator.hass.async_create_task.assert_not_called()
    # DTO патчнут (temperature: 200 → 225)
    new_dto = coordinator.devices["dev-1"]
    by_key = {av.key: av for av in new_dto.reported_state}
    assert by_key["temperature"].integer_value == 225
    # Entities пересобраны для этого устройства
    assert "dev-1" in coordinator.entities
    # _async_apply_push_data вызван
    coordinator._async_apply_push_data.assert_called_once()


@pytest.mark.asyncio
async def test_on_ws_device_state_ignores_none_state(coordinator):
    msg = SocketMessageDto(state=None)
    await coordinator._on_ws_device_state(msg)
    coordinator.hass.async_create_task.assert_not_called()


@pytest.mark.asyncio
async def test_on_ws_device_state_ignores_empty_reported_state(coordinator):
    msg = SocketMessageDto(state=StateDto(reported_state=[], timestamp=None))
    await coordinator._on_ws_device_state(msg)
    coordinator.hass.async_create_task.assert_not_called()


@pytest.mark.asyncio
async def test_on_ws_devman_event_is_logged_for_devtools(coordinator):
    """DEVMAN_EVENT попадает в журнал DevTools с device_id и payload."""
    msg = SocketMessageDto(event=DevmanDto(device_id="scenario-1"))
    await coordinator._on_ws_devman_event(msg)
    (record,) = list(coordinator.ws_devtools.log)
    assert record["topic"] == "DEVMAN_EVENT"
    assert record["device_id"] == "scenario-1"
    assert record["payload"] == {"device_id": "scenario-1"}


@pytest.mark.asyncio
async def test_on_ws_devman_event_no_event_payload(coordinator):
    """Если event=None — в журнал ничего не пишется."""
    await coordinator._on_ws_devman_event(SocketMessageDto(event=None))
    assert list(coordinator.ws_devtools.log) == []


def test_start_ws_task_creates_background_task(coordinator):
    """_start_ws_task регистрирует WS-задачу + стартует intent poller
    (poller теперь живёт в IntentDispatcher — SOLID-рефакторинг)."""
    coordinator._ws_task = None
    fake_task = MagicMock()
    coordinator.hass.async_create_background_task = MagicMock(return_value=fake_task)
    coordinator.intent_dispatcher = MagicMock()

    coordinator._start_ws_task()

    coordinator.hass.async_create_background_task.assert_called_once()
    coordinator.hass.async_create_background_task.call_args.args[0].close()
    assert coordinator._ws_task is fake_task
    coordinator.intent_dispatcher.start_poller.assert_called_once()


def test_start_ws_task_swallows_exception(coordinator):
    """Ошибка регистрации фоновой задачи — глотается, polling-only mode."""
    coordinator._ws_task = None
    coordinator.hass.async_create_background_task = MagicMock(
        side_effect=RuntimeError("loop closed")
    )
    coordinator.intent_dispatcher = MagicMock()

    coordinator._start_ws_task()  # не должно бросить

    from inspect import CORO_CLOSED, getcoroutinestate

    subscription = coordinator.hass.async_create_background_task.call_args.args[0]
    assert getcoroutinestate(subscription) == CORO_CLOSED
    assert coordinator._ws_task is None
    # poller стартует независимо (сам глотает свои ошибки).
    coordinator.intent_dispatcher.start_poller.assert_called_once()


@pytest.mark.asyncio
async def test_run_ws_creates_client_and_runs(coordinator):
    """Happy path: WebSocketClient создан с self._auth_manager и .run() вызван.

    Во время `run()` `_ws_client` ссылается на созданный клиент (чтобы
    `ws_connected` property работал). После завершения `run()` finally-блок
    сбрасывает `_ws_client = None`, чтобы следующий polling tick не видел
    stale reference на завершённый клиент.
    """
    fake_ws_client = AsyncMock()

    # Фиксируем значение _ws_client во время run() — оно должно указывать на клиента
    observed_during_run: list = []

    async def run_side_effect() -> None:
        observed_during_run.append(coordinator._ws_client)

    fake_ws_client.run = AsyncMock(side_effect=run_side_effect)
    coordinator._on_ws_home_variable = AsyncMock()

    with (
        patch("custom_components.sberhome.coordinator.async_get_clientsession") as mock_session,
        patch(
            "custom_components.sberhome.coordinator.WebSocketClient",
            return_value=fake_ws_client,
        ) as ws_constructor,
        patch("custom_components.sberhome.coordinator.make_aiohttp_factory") as mock_factory,
    ):
        mock_session.return_value = MagicMock()
        mock_factory.return_value = MagicMock()

        await coordinator._run_ws()

    assert observed_during_run == [fake_ws_client]
    fake_ws_client.run.assert_awaited_once()
    # finally сбросил клиент (часть фикса #6 — см. test_run_ws_clears_client_on_completion)
    assert coordinator._ws_client is None

    kwargs = ws_constructor.call_args.kwargs
    assert "SCENARIO_HOME_CHANGE_VARIABLE" in kwargs["topics"]
    message = SocketMessageDto.from_dict({"scenario_home_change_variable": {"id": "opaque"}})
    await kwargs["callback"](message)
    coordinator._on_ws_home_variable.assert_awaited_once_with(message)


@pytest.mark.asyncio
async def test_run_ws_logs_unexpected_exception(coordinator):
    """Если WebSocketClient.run() бросил неожиданное — логируем и не падаем."""
    fake_ws_client = AsyncMock()
    fake_ws_client.run.side_effect = RuntimeError("network broken")

    with (
        patch("custom_components.sberhome.coordinator.async_get_clientsession"),
        patch(
            "custom_components.sberhome.coordinator.WebSocketClient",
            return_value=fake_ws_client,
        ),
        patch("custom_components.sberhome.coordinator.make_aiohttp_factory"),
    ):
        await coordinator._run_ws()  # не должно бросить


@pytest.mark.asyncio
async def test_update_data_starts_ws_when_task_is_none(coordinator):
    """При первом успешном polling (без активного _ws_task) — стартует WS task."""
    coordinator._ws_task = None
    coordinator._start_ws_task = MagicMock()

    await coordinator._async_update_data()

    coordinator._start_ws_task.assert_called_once()


@pytest.mark.asyncio
async def test_update_data_does_not_restart_ws_when_already_running(coordinator):
    """Если _ws_task уже запущен — повторно не стартуем."""
    # _ws_task уже truthy MagicMock из фикстуры, .done()=False
    coordinator._start_ws_task = MagicMock()

    await coordinator._async_update_data()

    coordinator._start_ws_task.assert_not_called()


@pytest.mark.asyncio
async def test_update_data_restarts_ws_when_task_is_done(coordinator):
    """Если `_ws_task.done()=True` (завершился после max_consecutive_failures) —
    `_async_update_data` должен запустить новый. Без `.done()` проверки
    прошлая реализация `if self._ws_task is None` застревала в degraded
    polling-only mode (P0 баг #6)."""
    coordinator._ws_task.done = MagicMock(return_value=True)
    coordinator._start_ws_task = MagicMock()

    await coordinator._async_update_data()

    coordinator._start_ws_task.assert_called_once()


@pytest.mark.asyncio
async def test_run_ws_clears_client_on_completion(coordinator):
    """После завершения `_run_ws` (нормальное или unexpected) `_ws_client`
    должен быть сброшен на None — иначе `ws_connected` property продолжал
    бы показывать `is_connected` мёртвого клиента, и следующий polling
    tick с `.done() == True` пытался бы рестартовать, оставляя старый
    dead-reference."""
    fake_ws_client = AsyncMock()
    fake_ws_client.run = AsyncMock(return_value=None)

    with (
        patch("custom_components.sberhome.coordinator.async_get_clientsession"),
        patch(
            "custom_components.sberhome.coordinator.WebSocketClient",
            return_value=fake_ws_client,
        ),
        patch("custom_components.sberhome.coordinator.make_aiohttp_factory"),
    ):
        coordinator._ws_client = None

        await coordinator._run_ws()

    # Run вернулся → finally сбросил клиент
    assert coordinator._ws_client is None


@pytest.mark.asyncio
async def test_update_data_restores_user_interval_after_429(coordinator):
    """После rate-limit interval повышается; следующий успешный update — восстанавливает."""
    from datetime import timedelta

    coordinator.update_interval = timedelta(seconds=120)  # эмулируем после 429
    coordinator._user_update_interval = timedelta(seconds=30)

    await coordinator._async_update_data()

    assert coordinator.update_interval == timedelta(seconds=30)


# ----------------------------------------------------------------------
# PR #2: DTO + entities cache
# ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_update_data_populates_devices_and_entities(coordinator, mock_client):
    """После refresh coordinator.devices содержит DeviceDto, entities — HaEntityData."""
    from salute_client.home.dto.device import DeviceDto

    # mock_client.state уже наполнен в fixture через update_from_flat(mock_devices).
    # device_service.refresh — noop в моке, state остаётся pre-populated.
    await coordinator._async_update_data()

    assert "device_light_1" in coordinator.devices
    assert isinstance(coordinator.devices["device_light_1"], DeviceDto)
    from homeassistant.const import Platform

    light_entities = coordinator.entities["device_light_1"]
    platforms = {e.platform for e in light_entities}
    assert Platform.LIGHT in platforms


@pytest.mark.asyncio
async def test_update_data_with_unknown_image_yields_empty_entities(coordinator, mock_client):
    """Категория unknown → entities=[] но devices DTO всё равно есть."""
    from salute_client.home.dto.device import DeviceDto

    raw = {
        "id": "alien-1",
        "image_set_type": "completely_unknown_xyz",
        "name": "Alien",
    }
    alien_dto = DeviceDto.from_dict(raw)
    mock_client.state._devices = {"alien-1": alien_dto}

    await coordinator._async_update_data()

    assert "alien-1" in coordinator.devices
    assert coordinator.entities["alien-1"] == []


def test_rebuild_entities_idempotent(coordinator, mock_client):
    """Многократный rebuild_entities — детерминирован, не растёт."""
    coordinator._rebuild_entities_from_state_cache()
    first_devices = set(coordinator.devices.keys())
    first_count = sum(len(es) for es in coordinator.entities.values())

    coordinator._rebuild_entities_from_state_cache()
    assert set(coordinator.devices.keys()) == first_devices
    assert sum(len(es) for es in coordinator.entities.values()) == first_count


# -------------------------------------------------------------------------
# WS message direction + record_command
# -------------------------------------------------------------------------


def test_record_ws_message_defaults_to_in_direction(coordinator):
    """Записи от _on_ws_* — входящие ("in"). Это default в записи, так что
    уже заложенные DEVICE_STATE/DEVMAN_EVENT не поломались с добавлением поля."""
    coordinator._record_ws_message(topic="DEVICE_STATE", device_id="d1", payload={"k": 1})
    assert len(coordinator._ws_log) == 1
    record = coordinator._ws_log[0]
    assert record["direction"] == "in"
    assert record["topic"] == "DEVICE_STATE"
    assert record["device_id"] == "d1"


def test_record_command_marks_outbound(coordinator):
    """`record_command` должен попадать в ring buffer как direction='out'
    с topic='COMMAND' — для корреляции исходящих команд с входящими push'ами."""
    state = [{"key": "on_off", "bool_value": True}]
    coordinator.record_command("dev-42", state)

    assert len(coordinator._ws_log) == 1
    record = coordinator._ws_log[0]
    assert record["direction"] == "out"
    assert record["topic"] == "COMMAND"
    assert record["device_id"] == "dev-42"
    assert record["payload"] == {"desired_state": state}


@pytest.mark.asyncio
async def test_on_ws_other_topic_logs_but_does_not_patch(coordinator):
    """Unknown topic (напр. SCENARIO_WIDGETS) — просто логируем с payload=msg.to_dict(),
    без patch state_cache / fire event / request_refresh."""
    from salute_client.home.dto.scenario import ScenarioWidgetDto

    coordinator.state_cache.patch_device_state = MagicMock()

    msg = SocketMessageDto(scenario_widget=ScenarioWidgetDto())

    await coordinator._on_ws_other_topic(msg)

    assert len(coordinator._ws_log) == 1
    record = coordinator._ws_log[0]
    assert record["direction"] == "in"
    assert record["topic"] == "scenario_widgets"
    # Никакого side-effects на state_cache / refresh
    coordinator.hass.async_create_task.assert_not_called()
    coordinator.state_cache.patch_device_state.assert_not_called()


# -------------------------------------------------------------------------
# Adaptive polling interval (WS connected → 10 мин, offline → user-setting)
# -------------------------------------------------------------------------


def test_desired_update_interval_when_ws_connected(coordinator):
    """Когда WS connected — polling ослабляется до 10 мин. State уже
    приходит push'ами, tree polling нужен только для discovery."""
    from datetime import timedelta

    fake_client = MagicMock()
    fake_client.is_connected = True
    coordinator._ws_client = fake_client

    assert coordinator._desired_update_interval() == timedelta(seconds=600)


def test_desired_update_interval_when_ws_offline(coordinator):
    """WS offline — возвращаемся к user-настраиваемому интервалу (default 30 сек)."""
    from datetime import timedelta

    coordinator._ws_client = None
    coordinator._user_update_interval = timedelta(seconds=30)

    assert coordinator._desired_update_interval() == timedelta(seconds=30)


@pytest.mark.asyncio
async def test_update_data_switches_to_long_interval_when_ws_connected(coordinator):
    """После успешного polling с активным WS — interval становится 10 мин."""
    from datetime import timedelta

    fake_client = MagicMock()
    fake_client.is_connected = True
    coordinator._ws_client = fake_client

    await coordinator._async_update_data()

    assert coordinator.update_interval == timedelta(seconds=600)


@pytest.mark.asyncio
async def test_group_state_push_triggers_listeners_update(coordinator):
    """GROUP_STATE WS push дёргает async_update_listeners (для group-switches)."""
    from salute_client.home import SocketMessageDto

    msg = MagicMock(spec=SocketMessageDto)
    msg.topic = MagicMock(value="group_state")
    msg.to_dict = MagicMock(return_value={})
    msg.target_device_id = "grp-1"
    msg.group_state = None

    with patch.object(coordinator, "async_update_listeners") as mock_update:
        await coordinator._on_ws_group_state(msg)
    mock_update.assert_called_once()


# ---------------------------------------------------------------------------
# _prune_stale_devices — issue #25 (PR #26): виртуальные device_registry
# записи (home:{id}, indicator, scenarios, group:{id}) НЕ должны попадать
# в stale-list, иначе NotifyEntity / IndicatorLight / ScenarioButton /
# SwitchGroup каскадно удаляются при каждом refresh.
# ---------------------------------------------------------------------------


def _make_device_entry(identifiers: set[tuple[str, str]]) -> MagicMock:
    """Минимальный mock DeviceEntry для тестов pruning."""
    entry = MagicMock()
    entry.id = f"reg-{hash(frozenset(identifiers))}"
    entry.identifiers = identifiers
    return entry


def _patch_prune_state(coordinator, homes, groups, real_devices):
    """Configure state_cache + config_entry для prune-теста.

    enabled_device_ids — property, читает options[CONF_ENABLED_DEVICE_IDS];
    пустой options-dict даёт None (= passthrough, без фильтра).
    """
    coordinator.state_cache.get_homes = MagicMock(return_value=homes)
    coordinator.state_cache.get_all_groups = MagicMock(return_value=groups)
    coordinator.state_cache.get_all_devices = MagicMock(return_value=real_devices)
    coordinator.config_entry = MagicMock()
    coordinator.config_entry.entry_id = "test-entry"
    coordinator.config_entry.options = {}


def test_prune_stale_devices_keeps_virtual_entities(coordinator):
    """home:/group:/indicator/scenarios identifiers НЕ удаляются.

    Регрессия issue #25 (внешний PR #26): без этого whitelist'а sber
    notify, indicator LED, scenario button, switch_groups выпиливаются
    при каждом refresh — entities пропадают через секунды после старта.
    """
    from custom_components.sberhome.const import DOMAIN

    home = MagicMock()
    home.id = "home-A"
    _patch_prune_state(coordinator, homes=[home], groups={"grp-1": MagicMock()}, real_devices={})

    device_reg = MagicMock()
    virtual_entries = [
        _make_device_entry({(DOMAIN, "home:home-A")}),
        _make_device_entry({(DOMAIN, "group:grp-1")}),
        _make_device_entry({(DOMAIN, "indicator")}),
        _make_device_entry({(DOMAIN, "scenarios")}),
    ]
    device_reg.async_remove_device = MagicMock()
    with (
        patch(
            "homeassistant.helpers.device_registry.async_get",
            return_value=device_reg,
        ),
        patch(
            "homeassistant.helpers.device_registry.async_entries_for_config_entry",
            return_value=virtual_entries,
        ),
    ):
        # Несколько опросов подряд: отсрочка чистки не должна маскировать
        # удаление. В аккаунте нет ни одного устройства (и колонки), но
        # индикатор остаётся — его настраивают и розеткам/выключателям.
        for _ in range(PRUNE_MIN_CONSECUTIVE_MISSES + 1):
            coordinator._prune_stale_devices()

    device_reg.async_remove_device.assert_not_called()


def test_prune_stale_devices_removes_truly_stale(coordinator):
    """Записи с identifier'ами, которых нет ни среди реальных, ни среди
    виртуальных — действительно удаляются (защита от false-negative)."""
    from custom_components.sberhome.const import DOMAIN

    _patch_prune_state(coordinator, homes=[], groups={}, real_devices={})
    stale_entry = _make_device_entry({(DOMAIN, "gone-device-uuid")})
    device_reg = MagicMock()
    device_reg.async_remove_device = MagicMock()
    with (
        patch(
            "homeassistant.helpers.device_registry.async_get",
            return_value=device_reg,
        ),
        patch(
            "homeassistant.helpers.device_registry.async_entries_for_config_entry",
            return_value=[stale_entry],
        ),
    ):
        # Отсрочка: одиночный промах ничего не доказывает — облако могло не
        # отдать устройство в конкретной выдаче. Удаление наступает только
        # после нескольких промахов подряд.
        coordinator._prune_stale_devices()
        device_reg.async_remove_device.assert_not_called()
        for _ in range(PRUNE_MIN_CONSECUTIVE_MISSES - 1):
            coordinator._prune_stale_devices()

    device_reg.async_remove_device.assert_called_once_with(stale_entry.id)


def test_prune_stale_devices_miss_counter_resets_on_return(coordinator):
    """Вернулось до истечения отсрочки — счётчик обнуляется.

    Иначе устройство с нестабильной связью накопило бы промахи за неделю и
    было бы удалено, хотя каждый раз возвращалось.
    """
    from custom_components.sberhome.const import DOMAIN

    stale_entry = _make_device_entry({(DOMAIN, "flaky-device")})
    device_reg = MagicMock()
    device_reg.async_remove_device = MagicMock()

    def _prune():
        with (
            patch(
                "homeassistant.helpers.device_registry.async_get",
                return_value=device_reg,
            ),
            patch(
                "homeassistant.helpers.device_registry.async_entries_for_config_entry",
                return_value=[stale_entry],
            ),
        ):
            coordinator._prune_stale_devices()

    _patch_prune_state(coordinator, homes=[], groups={}, real_devices={})
    _prune()
    # Устройство вернулось в выдачу — прогресс отсрочки сбрасывается.
    _patch_prune_state(
        coordinator,
        homes=[],
        groups={},
        real_devices={"flaky-device": MagicMock(serial_number=None, id="flaky-device")},
    )
    _prune()
    _patch_prune_state(coordinator, homes=[], groups={}, real_devices={})
    for _ in range(PRUNE_MIN_CONSECUTIVE_MISSES - 1):
        _prune()

    device_reg.async_remove_device.assert_not_called()


def test_prune_stale_devices_unknown_home_id_still_removed(coordinator):
    """`home:{id}` для home'а которого больше нет в state_cache — удаляется.

    Защита от false-positive: whitelist'им только ACTUALLY живые home/group,
    не любой identifier с префиксом."""
    from custom_components.sberhome.const import DOMAIN

    _patch_prune_state(coordinator, homes=[], groups={}, real_devices={})
    orphan = _make_device_entry({(DOMAIN, "home:home-gone")})
    device_reg = MagicMock()
    device_reg.async_remove_device = MagicMock()
    with (
        patch(
            "homeassistant.helpers.device_registry.async_get",
            return_value=device_reg,
        ),
        patch(
            "homeassistant.helpers.device_registry.async_entries_for_config_entry",
            return_value=[orphan],
        ),
    ):
        for _ in range(PRUNE_MIN_CONSECUTIVE_MISSES):
            coordinator._prune_stale_devices()

    device_reg.async_remove_device.assert_called_once_with(orphan.id)


# Intent dispatcher тесты полностью переехали в tests/test_voice_intents.py
# (issue #35 rearchitect v5.10.8: coalesce-flag worker + datetime cursor +
# safety-net poller + home_id hint + dedup + saturation warning).


@pytest.mark.asyncio
async def test_failed_updates_are_counted_in_a_row_and_remembered(coordinator, mock_client):
    """Панель показывает, сколько обновлений подряд упало и чем именно."""
    mock_client.device_service.refresh.side_effect = NetworkError("dns: try again")
    for _ in range(2):
        with pytest.raises(UpdateFailed):
            await coordinator._async_update_data()

    assert coordinator.consecutive_failures == 2
    assert coordinator.last_error["kind"] == "NetworkError"
    assert "dns: try again" in coordinator.last_error["message"]
    assert coordinator.last_error["at"] > 0

    mock_client.device_service.refresh.side_effect = None
    await coordinator._async_update_data()
    assert coordinator.consecutive_failures == 0
    assert coordinator.last_error["kind"] == "NetworkError", (
        "the last error stays visible after recovery"
    )


def test_disabled_background_polls_are_listed(coordinator):
    """Опрос, отключившийся после ошибки, раньше нигде не был виден."""
    for poll in (
        coordinator._scenarios_poll,
        coordinator._ota_poll,
        coordinator._discover_poll,
        coordinator._indicator_poll,
        coordinator._staros.poll,
    ):
        poll.disabled = False
    assert coordinator.disabled_background_polls() == []
    coordinator._scenarios_poll.disabled = True
    coordinator._indicator_poll.disabled = True
    assert coordinator.disabled_background_polls() == ["Scenario", "Indicator"]


@pytest.mark.asyncio
async def test_health_hook_runs_after_failed_and_successful_updates(coordinator, mock_client):
    """Repairs обновляются и при падении, и после восстановления."""
    calls: list[int] = []
    coordinator.on_health_changed = lambda: calls.append(coordinator.consecutive_failures)

    mock_client.device_service.refresh.side_effect = NetworkError("timeout")
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()
    mock_client.device_service.refresh.side_effect = None
    await coordinator._async_update_data()

    assert calls == [1, 0]


@pytest.mark.asyncio
async def test_unsupported_endpoint_is_not_reported_as_a_failure(coordinator):
    """405/404/403 — аккаунт не поддерживает опрос; это не сбой и не повод чинить."""
    from salute_client.exceptions import ApiError as CoreApiError

    from custom_components.sberhome.runtime.polling import ThrottledPoll

    poll = ThrottledPoll(3600, "Discovery")

    async def unsupported():
        raise CoreApiError(405, "Method Not Allowed")

    await poll.async_run(unsupported)
    assert poll.disabled is True
    assert poll.unsupported is True
    assert "405" in poll.last_error


@pytest.mark.asyncio
async def test_real_failure_is_reported_with_its_reason(coordinator):
    from custom_components.sberhome.runtime.polling import ThrottledPoll

    poll = ThrottledPoll(3600, "Indicator")

    async def broken():
        raise ValueError("unexpected payload")

    await poll.async_run(broken)
    assert poll.disabled is True
    assert poll.unsupported is False
    assert poll.last_error == "ValueError: unexpected payload"


def test_only_failed_polls_count_as_disabled(coordinator):
    for poll in (
        coordinator._scenarios_poll,
        coordinator._ota_poll,
        coordinator._discover_poll,
        coordinator._indicator_poll,
        coordinator._staros.poll,
    ):
        poll.disabled = False
    coordinator._discover_poll.disabled = True
    coordinator._discover_poll.unsupported = True
    coordinator._indicator_poll.disabled = True
    coordinator._indicator_poll.last_error = "ValueError: x"

    assert coordinator.disabled_background_polls() == ["Indicator"]
    assert coordinator.background_poll_states() == [
        {"name": "Discovery", "state": "unsupported", "error": None},
        {"name": "Indicator", "state": "failed", "error": "ValueError: x"},
    ]


def test_reset_background_polls_makes_them_run_again(coordinator):
    """«Обновить» в панели снимает отключение со всех фоновых опросов."""
    coordinator._indicator_poll.disabled = True
    coordinator._indicator_poll.last_error = "ValueError: x"
    coordinator._indicator_poll.last_poll_at = 123.0

    coordinator.reset_background_polls()

    assert coordinator._indicator_poll.disabled is False
    assert coordinator._indicator_poll.last_error is None
    assert coordinator._indicator_poll.due(124.0) is True
