"""Тесты домена настроек колонок в координаторе."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.const import STATE_OFF, STATE_ON, Platform
from salute_client.exceptions import ApiError, AuthError
from salute_client.home.dto.settings import (
    SettingScreenDto,
    StarosDeviceDto,
)

from custom_components.sberhome.adapters.staros import StarosSettingEntity
from custom_components.sberhome.coordinator import SberHomeCoordinator
from custom_components.sberhome.runtime.staros import StarosSettings


def _screen() -> SettingScreenDto:
    return SettingScreenDto.from_dict(
        {
            "header": "Настройки",
            "settings": [
                {"id": "child", "type": "TOGGLE", "title": "Детский режим", "enabled": True},
                {"id": "vol", "type": "SLIDER", "value": 3, "min": 0, "max": 10},
            ],
        }
    )


def _coord(api) -> SberHomeCoordinator:
    coord = SberHomeCoordinator.__new__(SberHomeCoordinator)
    coord._staros = StarosSettings(api, on_change=lambda: coord._async_apply_push_data(coord.data))
    coord._staros_ws_trigger_at = None
    coord.state_cache = MagicMock()
    coord.state_cache.get_all_devices = MagicMock(return_value={})
    coord.data = {}
    coord._async_apply_push_data = MagicMock()
    return coord


@pytest.mark.asyncio
async def test_maybe_poll_staros_populates_entities():
    api = AsyncMock()
    api.list_devices = AsyncMock(
        return_value=[
            StarosDeviceDto(device_id="d1", serial_number="SN1", product="sberboom", name="Колонка")
        ]
    )
    api.get_settings_deep = AsyncMock(return_value=_screen())
    coord = _coord(api)

    await coord._staros.async_poll()

    assert coord.staros_devices[0].serial_number == "SN1"
    ents = coord.staros_settings_entities["SN1"]
    # child(TOGGLE)→switch, vol(SLIDER)→number, плюс синтезированный эквалайзер
    # (product=sberboom поддерживает EQ, узла в дереве нет) → switch+select+5 полос.
    assert {e.platform for e in ents} == {
        Platform.SWITCH,
        Platform.NUMBER,
        Platform.SELECT,
    }
    eq = [e for e in ents if e.eq_group]
    assert len([e for e in eq if e.eq_role == "band"]) == 5


@pytest.mark.asyncio
async def test_staros_synthesizes_equalizer_when_absent():
    """Нет узла эквалайзера в дереве + поддерживаемый продукт → синтез."""
    api = AsyncMock()
    api.list_devices = AsyncMock(
        return_value=[StarosDeviceDto(device_id="d1", serial_number="SN1", product="sberboom-r2")]
    )
    api.get_settings_deep = AsyncMock(return_value=_screen())
    coord = _coord(api)

    await coord.async_refresh_staros()
    eq = [e for e in coord.staros_settings_entities["SN1"] if e.eq_group]
    assert len(eq) == 7  # enabled + preset + 5 полос
    assert any(e.eq_role == "preset" for e in eq)


def _confirm_pair(coord):
    from salute_mapper.records import Pair

    coord.state_cache.get_all_devices.return_value = {"P": MagicMock(serial_number="PAIR")}
    coord.stereo_pairs = {"P": Pair("confirmed", "L", "R", "pair-id")}


@pytest.mark.asyncio
async def test_stereopair_has_one_equalizer_target_and_reverts_to_speakers():
    api = AsyncMock()
    api.list_devices.return_value = [
        StarosDeviceDto(device_id="pair", serial_number="PAIR", product="stereopair")
    ]
    api.get_settings_deep.return_value = _screen()
    coord = _coord(api)
    assert await coord.async_refresh_staros()
    # Do not let a partial cloud response reset the saved user curve to zeros.
    assert not any(e.eq_group for e in coord.staros_settings_entities["PAIR"])
    api.get_settings_deep.return_value = SettingScreenDto.from_dict(
        {"settings": [{"id": "equalizer", "type": "EQUALIZER", "presets": {"Ровный": [0]}}]}
    )
    assert await coord.async_refresh_staros()
    assert coord.staros_settings_entities["PAIR"] == []
    api.get_settings_deep.return_value = SettingScreenDto.from_dict(
        {
            "settings": [
                {
                    "id": "equalizer",
                    "type": "EQUALIZER",
                    "enabled": True,
                    "activePreset": "Ровный",
                    "userPreset": {"user": [0, 0, 0, 0, 0]},
                    "presets": {"Ровный": [0, 0, 0, 0, 0], "Басы": [3.5, 1.5, 0, 0, 0]},
                }
            ]
        }
    )
    assert await coord.async_refresh_staros()
    eq = [e for e in coord.staros_settings_entities["PAIR"] if e.eq_group]
    assert [e.eq_role for e in eq] == ["enabled", "preset", "band", "band", "band", "band", "band"]
    api.set_setting.assert_not_called()
    _confirm_pair(coord)
    await coord.async_set_staros_setting(
        "PAIR", "stereopair", "equalizer__preset", "EQUALIZER", "Басы"
    )
    api.set_setting.assert_awaited_once()
    product, serial, node, kind, value = api.set_setting.await_args.args
    assert (product, serial, node, kind) == ("stereopair", "PAIR", "equalizer", "EQUALIZER")
    assert value["activePreset"] == "Басы"
    assert len(value["user"]) == 5

    api.get_settings_deep.return_value = _screen()
    api.list_devices.return_value = [
        StarosDeviceDto(device_id=side, serial_number=side, product="sberboom-r2")
        for side in ("left", "right")
    ]
    assert await coord.async_refresh_staros()
    assert set(coord.staros_settings_entities) == {"left", "right"}
    for group in coord.staros_settings_entities.values():
        assert len([e for e in group if e.eq_group]) == 7
    api.set_setting.assert_awaited_once()


@pytest.mark.asyncio
async def test_staros_named_preset_keeps_personal_curve_separate():
    api = AsyncMock()
    api.list_devices.return_value = [
        StarosDeviceDto(device_id="pair", serial_number="PAIR", product="stereopair")
    ]
    user = [1, 1.5, 4, 0, 4]
    flat = [0, 0, 0, 0, 0]
    bass = [3.5, 1.5, 0, 0, 0]
    node = {
        "type": "EQUALIZER",
        "id": "equalizer",
        "enabled": True,
        "activePreset": "Ровный",
        "userPreset": {"presetName": "Своя настройка", "user": user},
        "presets": {"Ровный": flat, "Басы": bass},
        "frequencies": ["300 Гц", "500 Гц", "1.4 кГц", "3,9 кГц", "6.5 кГц"],
        "minMaxStep": [-4, 4, 0.5],
    }
    api.get_settings_deep.return_value = SettingScreenDto.from_dict({"settings": [node]})
    coord = _coord(api)
    assert await coord.async_refresh_staros()

    _confirm_pair(coord)

    def bands():
        return [s for s in coord.staros_settings_entities["PAIR"] if s.eq_role == "band"]

    async def write(role, value):
        await coord.async_set_staros_setting(
            "PAIR", "stereopair", f"equalizer__{role}", "EQUALIZER", value
        )
        return api.set_setting.await_args.args[4]

    assert [s.state for s in bands()] == flat
    assert [s.eq_frequency for s in bands()] == [300, 500, 1400, 3900, 6500]
    assert await write("preset", "Басы") == {"enabled": True, "activePreset": "Басы", "user": user}
    assert [s.state for s in bands()] == bass
    assert await write("enabled", False) == {"enabled": False, "activePreset": "Басы", "user": user}
    await write("enabled", True)
    assert (await write("preset", "Своя настройка"))["activePreset"] == "user"
    assert [s.state for s in bands()] == user
    await write("preset", "Ровный")
    changed = [0, 0.5, 0, 0, 0]
    assert await write("band_1", 0.5) == {"enabled": True, "activePreset": "user", "user": changed}
    assert (await write("preset", "Басы"))["user"] == changed
    await write("preset", "Своя настройка")
    assert [s.state for s in bands()] == changed
    node.update(activePreset="user", userPreset={"user": flat})
    api.get_settings_deep.return_value = SettingScreenDto.from_dict({"settings": [node]})
    assert await coord.async_refresh_staros()
    assert (
        next(e for e in coord.staros_settings_entities["PAIR"] if e.eq_role == "preset").state
        == "Своя настройка"
    )


@pytest.mark.asyncio
async def test_restore_personal_equalizer_is_atomic_and_checks_preview():
    from salute_mapper.records import Pair

    api = AsyncMock()
    coord = _coord(api)
    coord.state_cache.get_all_devices.return_value = {"P": MagicMock(serial_number="PAIR")}
    coord.stereo_pairs = {"P": Pair("incomplete")}
    api.list_devices.return_value = [StarosDeviceDto(serial_number="PAIR", product="stereopair")]
    api.get_settings_deep.return_value = SettingScreenDto.from_dict(
        {
            "settings": [
                {
                    "type": "EQUALIZER",
                    "id": "eq",
                    "enabled": False,
                    "activePreset": "Ровный",
                    "userPreset": {"user": [3, 1]},
                    "presets": {"Ровный": [0, 0]},
                    "frequencies": [300, 500],
                    "minMaxStep": [-4, 4, 0.5],
                }
            ]
        }
    )
    await coord.async_refresh_staros()

    async def restore(levels, freq=(300, 500), expected=(3, 1)):
        await coord.async_restore_staros_equalizer("PAIR", "eq", list(freq), levels, list(expected))

    with pytest.raises(ValueError, match="Stereo pair changed"):
        await restore([0, 1])
    coord.stereo_pairs = {"P": Pair("confirmed", "L", "R", "pair-id")}
    for levels in ([], [1], [1, 2, 3], [0, -4.5], [0.1, 1], [True, 1], [float("nan"), 1]):
        with pytest.raises(ValueError):
            await restore(levels)
    with pytest.raises(ValueError):
        await restore([0, 1], (100, 500))
    with pytest.raises(ValueError):
        await restore([0, 1], expected=(0, 0))
    api.set_setting.assert_not_called()
    api.set_setting.side_effect = AuthError("auth")
    with pytest.raises(AuthError):
        await restore([-1.5, 2])
    api.set_setting.reset_mock(side_effect=True)
    await restore([-1.5, 2])
    api.set_setting.assert_awaited_once_with(
        "stereopair",
        "PAIR",
        "eq",
        "EQUALIZER",
        {"enabled": False, "activePreset": "user", "user": [-1.5, 2]},
    )
    assert [s.state for s in coord.staros_settings_entities["PAIR"] if s.eq_role == "band"] == [
        -1.5,
        2,
    ]
    await coord.async_set_staros_setting("PAIR", "stereopair", "eq__preset", "EQUALIZER", "Ровный")
    assert api.set_setting.await_args.args[4]["user"] == [-1.5, 2]
    with pytest.raises(ValueError):
        await restore([0, 0])


@pytest.mark.asyncio
async def test_manual_curve_survives_synthetic_eq_poll_and_preset_switches():
    api = AsyncMock()
    api.list_devices.return_value = [StarosDeviceDto(serial_number="SN1", product="sberboom")]
    api.get_settings_deep.return_value = _screen()
    coord = _coord(api)
    await coord.async_refresh_staros()

    async def write(role, value):
        await coord.async_set_staros_setting(
            "SN1", "sberboom", f"equalizer__{role}", "EQUALIZER", value
        )
        return api.set_setting.await_args.args[4]["user"]

    manual = await write("band_3", 3)
    assert manual == [0, 0, 0, 3, 0]
    assert await write("preset", "Басы") == manual
    await coord.async_refresh_staros()
    assert await write("enabled", False) == manual
    assert await write("preset", "Своя настройка") == manual


@pytest.mark.asyncio
async def test_two_quick_band_edits_keep_both_changes():
    api = AsyncMock()

    async def delayed(*args):
        await asyncio.sleep(0)

    api.set_setting.side_effect = delayed
    coord = _coord(api)
    coord._staros.entities = {"SN1": _eq_group()}
    await asyncio.gather(
        coord.async_set_staros_setting("SN1", "sberboom", "equalizer__band_0", "EQUALIZER", 2.5),
        coord.async_set_staros_setting("SN1", "sberboom", "equalizer__band_1", "EQUALIZER", -2.0),
    )
    assert api.set_setting.await_args.args[4]["user"][:2] == [2.5, -2.0]


@pytest.mark.asyncio
async def test_staros_no_synthesis_for_unsupported_product():
    """Неподдерживаемый продукт (sberbox) → эквалайзер не синтезируется."""
    api = AsyncMock()
    api.list_devices = AsyncMock(
        return_value=[StarosDeviceDto(device_id="d1", serial_number="SN1", product="sberbox")]
    )
    api.get_settings_deep = AsyncMock(return_value=_screen())
    coord = _coord(api)

    await coord.async_refresh_staros()
    assert not any(e.eq_group for e in coord.staros_settings_entities["SN1"])


@pytest.mark.asyncio
async def test_staros_synthesis_carries_bands_across_poll():
    """Полосы, выставленные ранее, переносятся при повторном синтезе."""
    api = AsyncMock()
    api.list_devices = AsyncMock(
        return_value=[StarosDeviceDto(device_id="d1", serial_number="SN1", product="sberboom-r2")]
    )
    api.get_settings_deep = AsyncMock(return_value=_screen())
    coord = _coord(api)
    await coord.async_refresh_staros()
    # эмулируем правку полосы №2 пользователем
    ents = coord.staros_settings_entities["SN1"]
    import dataclasses

    coord.staros_settings_entities["SN1"] = [
        dataclasses.replace(e, state=3.5) if e.node_id == "equalizer__band_2" else e for e in ents
    ]

    await coord.async_refresh_staros()
    band2 = next(
        e for e in coord.staros_settings_entities["SN1"] if e.node_id == "equalizer__band_2"
    )
    assert band2.state == 3.5


@pytest.mark.asyncio
async def test_async_refresh_staros_bypasses_throttle():
    """Форс-опрос перечитывает настройки даже когда троттл ещё не истёк."""
    import time as _time

    api = AsyncMock()
    api.list_devices = AsyncMock(
        return_value=[StarosDeviceDto(device_id="d1", serial_number="SN1", product="sberboom")]
    )
    api.get_settings_deep = AsyncMock(return_value=_screen())
    coord = _coord(api)
    # троттл «только что поллили» — обычный poll был бы пропущен
    coord._staros.poll.last_poll_at = _time.time()

    ok = await coord.async_refresh_staros()
    assert ok is True
    api.get_settings_deep.assert_awaited()  # опрос всё же выполнен
    assert "SN1" in coord.staros_settings_entities
    coord._async_apply_push_data.assert_called()


@pytest.mark.asyncio
async def test_async_refresh_staros_noop_when_api_none():
    coord = _coord(None)
    assert await coord.async_refresh_staros() is False


@pytest.mark.asyncio
async def test_async_refresh_staros_cooldown_blocks_auto_but_not_manual():
    """В окне cooldown авто-перечитка пропускается, ручная — выполняется."""
    import time as _time

    api = AsyncMock()
    api.list_devices = AsyncMock(
        return_value=[StarosDeviceDto(device_id="d1", serial_number="SN1", product="sberboom")]
    )
    api.get_settings_deep = AsyncMock(return_value=_screen())
    coord = _coord(api)
    coord._staros._write_cooldown_until = _time.time() + 30  # только что писали

    # авто-путь (respect_cooldown=True) — пропущен
    assert await coord.async_refresh_staros(respect_cooldown=True) is False
    api.get_settings_deep.assert_not_awaited()

    # ручной путь — игнорирует cooldown
    assert await coord.async_refresh_staros() is True
    api.get_settings_deep.assert_awaited()


@pytest.mark.asyncio
async def test_staros_write_sets_cooldown():
    """Запись настройки взводит cooldown (защита optimistic от затирания)."""
    import time as _time

    api = AsyncMock()
    api.set_setting = AsyncMock()
    coord = _coord(api)
    coord._staros.entities = {
        "SN1": [
            StarosSettingEntity(
                platform=Platform.SWITCH,
                unique_id="staros_SN1_x",
                name="x",
                node_id="x",
                node_type="TOGGLE",
                product="sberboom",
                serial="SN1",
                state=STATE_OFF,
            )
        ]
    }
    before = _time.time()
    await coord.async_set_staros_setting("SN1", "sberboom", "x", "TOGGLE", True)
    assert coord._staros._write_cooldown_until > before


def test_ws_push_from_speaker_triggers_staros_refresh():
    """Gateway-WS push от колонки форсирует перечитку /v18 (throttled)."""
    api = AsyncMock()
    coord = _coord(api)
    coord.hass = MagicMock()
    scheduled: list = []
    coord.hass.async_create_task = lambda coro: scheduled.append(coro)

    dto = MagicMock()
    import unittest.mock as m

    with m.patch(
        "salute_mapper.gateway_entities.resolve_device_category",
        return_value="sber_speaker",
    ):
        coord._maybe_trigger_staros_from_push(dto)
        # второй push сразу — задушен троттлом
        coord._maybe_trigger_staros_from_push(dto)

    # ровно один запланированный refresh (второй придушен)
    assert len(scheduled) == 1
    # закрываем корутину, чтобы не было RuntimeWarning
    scheduled[0].close()


def test_ws_push_from_non_speaker_no_trigger():
    """Push от обычного устройства не дёргает staros."""
    api = AsyncMock()
    coord = _coord(api)
    coord.hass = MagicMock()
    scheduled: list = []
    coord.hass.async_create_task = lambda coro: scheduled.append(coro)
    import unittest.mock as m

    dto = MagicMock()
    with m.patch(
        "salute_mapper.gateway_entities.resolve_device_category",
        return_value="light",
    ):
        coord._maybe_trigger_staros_from_push(dto)
    assert scheduled == []


@pytest.mark.asyncio
async def test_maybe_poll_staros_gate_when_api_none():
    coord = _coord(None)
    # Не должно падать и ничего не трогает.
    await coord._staros.async_poll()
    assert coord.staros_settings_entities == {}


@pytest.mark.asyncio
async def test_maybe_poll_staros_auth_error_disables_domain():
    api = AsyncMock()
    api.list_devices = AsyncMock(side_effect=AuthError("no access"))
    coord = _coord(api)

    await coord._staros.async_poll()

    # AuthError гасит домен целиком.
    assert not coord.has_staros_settings()
    assert coord.has_staros_settings() is False


@pytest.mark.asyncio
async def test_maybe_poll_staros_forbidden_disables_domain():
    """403 канала настроек (транспорт больше не превращает его в AuthError) гасит домен."""
    api = AsyncMock()
    api.list_devices = AsyncMock(side_effect=ApiError(403, "forbidden"))
    coord = _coord(api)

    await coord._staros.async_poll()

    assert not coord.has_staros_settings()


@pytest.mark.asyncio
async def test_force_refresh_staros_forbidden_disables_domain():
    api = AsyncMock()
    api.list_devices = AsyncMock(side_effect=ApiError(403, "forbidden"))
    coord = _coord(api)

    assert await coord.async_refresh_staros() is False
    assert not coord.has_staros_settings()


@pytest.mark.asyncio
async def test_force_refresh_staros_other_api_error_kept():
    api = AsyncMock()
    api.list_devices = AsyncMock(side_effect=ApiError(500, "boom"))
    coord = _coord(api)

    assert await coord.async_refresh_staros() is False
    assert coord.has_staros_settings()


@pytest.mark.asyncio
async def test_maybe_poll_staros_other_error_kept():
    api = AsyncMock()
    api.list_devices = AsyncMock(side_effect=RuntimeError("boom"))
    coord = _coord(api)

    await coord._staros.async_poll()

    # Прочая ошибка не гасит домен насовсем (best-effort).
    assert coord.has_staros_settings()


@pytest.mark.asyncio
async def test_set_staros_setting_optimistic():
    api = AsyncMock()
    api.set_setting = AsyncMock()
    coord = _coord(api)
    spec = StarosSettingEntity(
        platform=Platform.SWITCH,
        unique_id="staros_SN1_child",
        name="Детский режим",
        node_id="child",
        node_type="TOGGLE",
        product="sberboom",
        serial="SN1",
        state=STATE_OFF,
    )
    coord._staros.entities = {"SN1": [spec]}

    await coord.async_set_staros_setting("SN1", "sberboom", "child", "TOGGLE", True)

    api.set_setting.assert_awaited_once_with("sberboom", "SN1", "child", "TOGGLE", True)
    assert coord.staros_settings_entities["SN1"][0].state == STATE_ON
    coord._async_apply_push_data.assert_called_once()


@pytest.mark.asyncio
async def test_set_staros_setting_gate_when_api_none():
    coord = _coord(None)
    coord._staros.entities = {}
    # Без api команда — no-op, без исключений.
    await coord.async_set_staros_setting("SN1", "p", "n", "TOGGLE", True)
    coord._async_apply_push_data.assert_not_called()


def test_staros_speaker_present_by_settings_device():
    coord = _coord(None)
    coord._staros.devices = [StarosDeviceDto(serial_number="SN1", product="SberBoom")]
    assert coord.staros_speaker_present() is True


def test_staros_speaker_present_false_when_none():
    coord = _coord(None)
    assert coord.staros_speaker_present() is False


def _eq_group() -> list[StarosSettingEntity]:
    """Набор сущностей эквалайзера (enabled + preset + 3 полосы)."""
    base = {
        "node_type": "EQUALIZER",
        "product": "sberboom",
        "serial": "SN1",
        "eq_group": "equalizer",
    }
    return [
        StarosSettingEntity(
            platform=Platform.SWITCH,
            unique_id="staros_SN1_equalizer_enabled",
            name="Эквалайзер",
            node_id="equalizer__enabled",
            state=STATE_ON,
            eq_role="enabled",
            **base,
        ),
        StarosSettingEntity(
            platform=Platform.SELECT,
            unique_id="staros_SN1_equalizer_preset",
            name="пресет",
            node_id="equalizer__preset",
            state="user",
            options=("flat", "user"),
            eq_role="preset",
            **base,
        ),
        StarosSettingEntity(
            platform=Platform.NUMBER,
            unique_id="staros_SN1_equalizer_band_0",
            name="60",
            node_id="equalizer__band_0",
            state=1.0,
            eq_role="band",
            eq_band_index=0,
            **base,
        ),
        StarosSettingEntity(
            platform=Platform.NUMBER,
            unique_id="staros_SN1_equalizer_band_1",
            name="230",
            node_id="equalizer__band_1",
            state=2.0,
            eq_role="band",
            eq_band_index=1,
            **base,
        ),
        StarosSettingEntity(
            platform=Platform.NUMBER,
            unique_id="staros_SN1_equalizer_band_2",
            name="910",
            node_id="equalizer__band_2",
            state=3.0,
            eq_role="band",
            eq_band_index=2,
            **base,
        ),
    ]


@pytest.mark.asyncio
async def test_set_staros_equalizer_reconstructs_full_object():
    api = AsyncMock()
    api.set_setting = AsyncMock()
    coord = _coord(api)
    coord._staros.entities = {"SN1": _eq_group()}

    # меняем полосу №2 на 4.0
    await coord.async_set_staros_setting("SN1", "sberboom", "equalizer__band_2", "EQUALIZER", 4.0)

    # set_setting вызван с id="equalizer", type="EQUALIZER" и ПОЛНЫМ объектом
    args = api.set_setting.await_args.args
    assert args[0] == "sberboom" and args[1] == "SN1"
    assert args[2] == "equalizer" and args[3] == "EQUALIZER"
    body = args[4]
    assert body["enabled"] is True
    assert body["activePreset"] == "user"
    assert body["user"] == [1.0, 2.0, 4.0]  # полоса 2 обновлена

    # optimistic: сущность полосы 2 обновилась
    band2 = next(
        e for e in coord.staros_settings_entities["SN1"] if e.node_id == "equalizer__band_2"
    )
    assert band2.state == 4.0


@pytest.mark.asyncio
async def test_set_staros_equalizer_toggle_enabled():
    api = AsyncMock()
    api.set_setting = AsyncMock()
    coord = _coord(api)
    coord._staros.entities = {"SN1": _eq_group()}

    await coord.async_set_staros_setting(
        "SN1", "sberboom", "equalizer__enabled", "EQUALIZER", False
    )
    body = api.set_setting.await_args.args[4]
    assert body["enabled"] is False
    assert body["user"] == [1.0, 2.0, 3.0]  # полосы не тронуты


@pytest.mark.asyncio
async def test_set_staros_equalizer_preset_applies_bands():
    """Выбор встроенного пресета выставляет его полосы + activePreset=имя."""
    from salute_mapper.staros import equalizer_preset_bands

    api = AsyncMock()
    api.set_setting = AsyncMock()
    coord = _coord(api)
    coord._staros.entities = {"SN1": _eq_group()}

    await coord.async_set_staros_setting(
        "SN1", "sberboom", "equalizer__preset", "EQUALIZER", "Басы"
    )

    body = api.set_setting.await_args.args[4]
    rock = equalizer_preset_bands("Басы")
    # группа _eq_group имеет 3 полосы — применяются первые 3 значения пресета
    assert body["user"] == [rock[0], rock[1], rock[2]]
    assert body["activePreset"] == "Басы"

    # optimistic: полосы И селект обновились локально (не только селект)
    ents = {e.node_id: e for e in coord.staros_settings_entities["SN1"]}
    assert ents["equalizer__preset"].state == "Басы"
    assert ents["equalizer__band_0"].state == rock[0]
    assert ents["equalizer__band_1"].state == rock[1]
    assert ents["equalizer__band_2"].state == rock[2]


@pytest.mark.asyncio
async def test_set_staros_equalizer_manual_preset_maps_to_user():
    """Пресет «Своя настройка» уходит на сервер как activePreset="user"."""
    api = AsyncMock()
    api.set_setting = AsyncMock()
    coord = _coord(api)
    coord._staros.entities = {"SN1": _eq_group()}

    await coord.async_set_staros_setting(
        "SN1", "sberboom", "equalizer__preset", "EQUALIZER", "Своя настройка"
    )
    body = api.set_setting.await_args.args[4]
    assert body["activePreset"] == "user"
    assert body["user"] == [1.0, 2.0, 3.0]  # полосы не тронуты


# ----- async_dump_staros_raw (сырой дамп дерева настроек) -----
def _devs() -> list[StarosDeviceDto]:
    return [
        StarosDeviceDto(device_id="d1", serial_number="SN1", product="sberboom", name="Кухня"),
        StarosDeviceDto(device_id="d2", serial_number="SN2", product="aura", name="Aura"),
    ]


@pytest.mark.asyncio
async def test_dump_staros_raw_collects_all_trees():
    api = AsyncMock()
    api.get_settings_raw_deep = AsyncMock(
        return_value={"settings": [{"id": "bt", "type": "TOGGLE"}]}
    )
    coord = _coord(api)
    coord._staros.devices = _devs()

    dump = await coord.async_dump_staros_raw()

    assert [d["serial"] for d in dump] == ["device-1", "device-2"]  # псевдонимы
    assert dump[0]["product"] == "sberboom"
    assert dump[0]["tree"]["settings"][0]["id"] == "bt"
    assert api.get_settings_raw_deep.await_count == 2


@pytest.mark.asyncio
async def test_dump_staros_raw_serial_filter():
    api = AsyncMock()
    api.get_settings_raw_deep = AsyncMock(return_value={"ok": True})
    coord = _coord(api)
    coord._staros.devices = _devs()

    dump = await coord.async_dump_staros_raw("SN2")

    assert len(dump) == 1 and dump[0]["serial"] == "device-1"  # псевдоним
    api.get_settings_raw_deep.assert_awaited_once_with("aura", "SN2")


@pytest.mark.asyncio
async def test_dump_staros_raw_captures_error_per_device():
    api = AsyncMock()
    api.get_settings_raw_deep = AsyncMock(side_effect=RuntimeError("boom"))
    coord = _coord(api)
    coord._staros.devices = _devs()[:1]

    dump = await coord.async_dump_staros_raw()

    assert "RuntimeError: boom" in dump[0]["tree"]["error"]


@pytest.mark.asyncio
async def test_dump_staros_raw_empty_when_channel_absent():
    coord = _coord(None)
    coord._staros.devices = _devs()
    assert await coord.async_dump_staros_raw() == []


@pytest.mark.asyncio
async def test_dump_staros_raw_redacts_ids_and_pseudonymises_serial():
    api = AsyncMock()
    api.get_settings_raw_deep = AsyncMock(
        return_value={
            "settings": [
                {"type": "COPY", "id": "deviceId", "value": "472502d68000000e425200001db64461"},
                {"type": "TOGGLE", "id": "assistant_sounds_enabled", "enabled": True},
            ]
        }
    )
    coord = _coord(api)
    coord._staros.devices = _devs()[:1]

    dump = await coord.async_dump_staros_raw()

    assert dump[0]["serial"] == "device-1"  # реальный serial не отдаётся
    assert dump[0]["product"] == "sberboom"  # product/name — сохраняются
    settings = dump[0]["tree"]["settings"]
    assert settings[0]["value"] == "**REDACTED**"  # идентификатор замаскирован
    assert settings[1]["enabled"] is True  # настройка — на месте


@pytest.mark.asyncio
async def test_poll_after_write_keeps_local_value_until_server_catches_up(freezer):
    api = AsyncMock()
    api.list_devices.return_value = [StarosDeviceDto(serial_number="SN1", product="sberboom")]
    api.get_settings_deep.return_value = _screen()
    changed = MagicMock()
    settings = StarosSettings(api, on_change=changed)
    await settings.async_refresh()
    settings.poll.interval = 1
    await settings.async_set("SN1", "sberboom", "child", "TOGGLE", False)
    freezer.tick(2)
    await settings.async_poll()
    api.list_devices.assert_awaited_once()
    assert next(e for e in settings.entities["SN1"] if e.node_id == "child").state == STATE_OFF

    freezer.tick(20)
    await settings.async_poll()
    assert api.list_devices.await_count == 2
    assert next(e for e in settings.entities["SN1"] if e.node_id == "child").state == STATE_ON
    assert changed.call_count == 2  # manual refresh and write, regular polls notify through HA


@pytest.mark.asyncio
async def test_dump_incomplete_device_preserves_diagnostics_without_invalid_cloud_requests():
    api = AsyncMock()
    settings = StarosSettings(api, on_change=MagicMock())
    settings.devices = [StarosDeviceDto(name="Unknown"), *_devs()[:1]]
    api.get_settings_raw_deep.return_value = {"settings": []}

    dump = await settings.async_dump_raw()
    api.get_settings_raw_deep.assert_awaited_once_with("sberboom", "SN1")
    assert [row["serial"] for row in dump] == ["device-1", "device-2"]
    assert "error" in dump[0]["tree"]
    assert dump[1]["tree"] == {"settings": []}


@pytest.mark.asyncio
async def test_serialized_equalizer_edits_build_from_last_successful_write():
    """Two pending edits must not reset one another or commit a rejected write."""
    api = AsyncMock()
    coord = _coord(api)
    coord._staros.entities = {"SN1": _eq_group()}
    started, release = asyncio.Event(), asyncio.Event()

    async def send(*args):
        started.set()
        await release.wait()

    api.set_setting.side_effect = send

    async def change(index, level):
        await coord.async_set_staros_setting(
            "SN1", "sberboom", f"equalizer__band_{index}", "EQUALIZER", level
        )

    first = asyncio.create_task(change(0, -1))
    await asyncio.wait_for(started.wait(), 2)
    second = asyncio.create_task(change(1, 0.5))
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(first, second)
    assert [call.args[4]["user"] for call in api.set_setting.await_args_list] == [
        [-1, 2, 3],
        [-1, 0.5, 3],
    ]
    before = list(coord.staros_settings_entities["SN1"])
    api.set_setting.side_effect = AuthError("rejected")
    with pytest.raises(AuthError):
        await change(2, 4)
    assert coord.staros_settings_entities["SN1"] == before


@pytest.mark.asyncio
@pytest.mark.parametrize("restore", [False, True])
async def test_waiting_equalizer_edit_rejects_replaced_pair(restore):
    """Same parent and group, different pair ID while the previous write runs."""
    from dataclasses import replace

    from salute_mapper.records import Pair

    api = AsyncMock()
    coord = _coord(api)
    coord.state_cache.get_all_devices.return_value = {"P": MagicMock(serial_number="PAIR")}
    coord.stereo_pairs = {"P": Pair("confirmed", "L", "R", "before")}
    coord._staros.entities = {
        "PAIR": [
            replace(e, product="stereopair", serial="PAIR", min_value=-4, max_value=4, step=0.5)
            for e in _eq_group()
        ]
    }
    started, release = asyncio.Event(), asyncio.Event()

    async def send(*args):
        started.set()
        await release.wait()

    api.set_setting.side_effect = send

    async def switch():
        await coord.async_set_staros_setting(
            "PAIR", "stereopair", "equalizer__enabled", "EQUALIZER", False
        )

    first = asyncio.create_task(switch())
    await asyncio.wait_for(started.wait(), 2)
    waiting = asyncio.create_task(
        coord.async_restore_staros_equalizer("PAIR", "equalizer", [None] * 3, [-1, 0, 1], [1, 2, 3])
        if restore
        else switch()
    )
    await asyncio.sleep(0)
    coord.stereo_pairs = {"P": Pair("confirmed", "L", "R2", "after")}
    release.set()
    await first
    with pytest.raises(ValueError, match="Stereo pair changed"):
        await waiting
    api.set_setting.assert_awaited_once()
    assert coord.staros_settings_entities["PAIR"][0].state == STATE_ON


@pytest.mark.asyncio
async def test_edit_equalizer_preserves_parallel_unrelated_setting():
    """Toggling a different control while EQ is pending must retain both changes."""
    api = AsyncMock()
    api.list_devices.return_value = [StarosDeviceDto(serial_number="SN1", product="sberboom")]
    api.get_settings_deep.return_value = _screen()
    coord = _coord(api)
    await coord.async_refresh_staros()

    async def send(product, serial, node_id, node_type, value):
        if node_type == "EQUALIZER":
            await coord.async_set_staros_setting("SN1", "sberboom", "child", "TOGGLE", False)

    api.set_setting.side_effect = send
    await coord.async_set_staros_setting("SN1", "sberboom", "equalizer__band_0", "EQUALIZER", 1)
    states = {e.node_id: e.state for e in coord.staros_settings_entities["SN1"]}
    assert states["child"] == STATE_OFF
    assert states["equalizer__band_0"] == 1
    assert api.set_setting.await_count == 2


@pytest.mark.asyncio
async def test_late_equalizer_reply_never_overwrites_a_replaced_screen():
    api = AsyncMock()
    coord = _coord(api)
    coord._staros.entities = {"SN1": _eq_group()}

    async def send(*args):
        coord._staros.entities["SN1"] = []

    api.set_setting.side_effect = send
    await coord.async_set_staros_setting(
        "SN1", "sberboom", "equalizer__enabled", "EQUALIZER", False
    )
    assert coord.staros_settings_entities["SN1"] == []
    coord._async_apply_push_data.assert_not_called()


@pytest.mark.asyncio
async def test_no_write_to_wrong_device_or_damaged_equalizer():
    from dataclasses import replace

    api = AsyncMock()
    coord = _coord(api)
    rows = _eq_group()
    coord._staros.entities = {"SN1": rows}

    async def write(node_id, value, product="sberboom"):
        await coord.async_set_staros_setting("SN1", product, node_id, "EQUALIZER", value)

    for node, value in (("gone", 1), ("enabled", "off"), ("preset", "unknown"), ("band_1", True)):
        with pytest.raises(ValueError):
            await write(f"equalizer__{node}", value)
    for product in ("other", "stereopair"):
        with pytest.raises(ValueError):
            await write("equalizer__enabled", False, product)
    for group in ("missing", "equalizer"):
        with pytest.raises(ValueError):
            await coord.async_restore_staros_equalizer(
                "SN1", group, [None] * 3, [1, 1, 1], [1, 2, 3]
            )
    for changed in (
        replace(rows[2], eq_band_index=2),
        replace(rows[2], step=0),
        replace(rows[1], eq_user_bands=(1.0,)),
    ):
        coord._staros.entities["SN1"] = [
            changed if e.node_id == changed.node_id else e for e in rows
        ]
        with pytest.raises(ValueError):
            await write("equalizer__band_0", 1.0)
    api.set_setting.assert_not_called()
    coord._async_apply_push_data.assert_not_called()
