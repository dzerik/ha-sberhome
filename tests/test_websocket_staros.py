"""Tests for the sberhome/staros/list WebSocket command.

Guards the payload shape the panel «Колонки» tab reads directly (devices,
settings grouped by serial, entity_id resolution).
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import STATE_ON, Platform

from custom_components.sberhome.aiosber.exceptions import AuthError
from custom_components.sberhome.sbermap import StarosSettingEntity
from custom_components.sberhome.websocket_api.staros import (
    ws_staros_dump,
    ws_staros_list,
    ws_staros_restore_equalizer,
)


def _band_spec() -> StarosSettingEntity:
    return StarosSettingEntity(
        platform=Platform.NUMBER,
        unique_id="staros_SN1_equalizer_band_0",
        name="Эквалайзер 60 Гц",
        node_id="equalizer__band_0",
        node_type="EQUALIZER",
        product="sberboom",
        serial="SN1",
        state=1.5,
        eq_group="equalizer",
        eq_role="band",
        eq_band_index=0,
        eq_frequency=60,
    )


def _switch_spec() -> StarosSettingEntity:
    return StarosSettingEntity(
        platform=Platform.SWITCH,
        unique_id="staros_SN1_child",
        name="Детский режим",
        node_id="child",
        node_type="TOGGLE",
        product="sberboom",
        serial="SN1",
        state=STATE_ON,
    )


def _coordinator() -> MagicMock:
    coord = MagicMock()
    dev = MagicMock()
    dev.serial_number = "SN1"
    dev.product = "sberboom-r2"
    dev.name = "Кухня"
    coord.staros_devices = [dev]
    coord.staros_settings_entities = {"SN1": [_band_spec(), _switch_spec()]}
    coord.has_staros_settings.return_value = True
    coord.staros_speaker_present.return_value = True
    return coord


@pytest.fixture
def connection():
    conn = MagicMock()
    conn.send_result = MagicMock()
    conn.send_error = MagicMock()
    return conn


@pytest.mark.parametrize(
    ("error", "code"),
    [(None, None), (ValueError(), "invalid_curve"), (AuthError("private"), "write_failed")],
)
async def test_staros_restore_equalizer(connection, error, code):
    coord = _coordinator()
    coord.async_restore_staros_equalizer = AsyncMock(side_effect=error)
    message = {
        "id": 9,
        "serial": "PAIR",
        "group": "eq",
        "frequencies": [100],
        "levels": [2],
        "expected": [-1],
    }
    with patch(
        "custom_components.sberhome.websocket_api.staros.get_coordinator", return_value=coord
    ):
        await ws_staros_restore_equalizer.__wrapped__(MagicMock(), connection, message)
    coord.async_restore_staros_equalizer.assert_awaited_once_with("PAIR", "eq", [100], [2], [-1])
    if code:
        assert connection.send_error.call_args.args[1] == code
        assert "private" not in str(connection.send_error.call_args)
        connection.send_result.assert_not_called()
    else:
        connection.send_result.assert_called_once_with(9, {"success": True})


def test_staros_list_returns_devices_and_settings(connection):
    coord = _coordinator()
    reg = MagicMock()
    reg.async_get_entity_id.side_effect = lambda platform, domain, uid: f"{platform}.{uid}"
    with (
        patch(
            "custom_components.sberhome.websocket_api.staros.get_coordinator",
            return_value=coord,
        ),
        patch(
            "custom_components.sberhome.websocket_api.staros.er.async_get",
            return_value=reg,
        ),
    ):
        ws_staros_list(MagicMock(), connection, {"id": 7})

    payload = connection.send_result.call_args[0][1]
    assert payload["available"] is True
    assert payload["speaker_present"] is True
    assert payload["devices"] == [{"serial": "SN1", "product": "sberboom-r2", "name": "Кухня"}]
    specs = payload["settings"]["SN1"]
    band = next(s for s in specs if s["eq_role"] == "band")
    assert band["eq_frequency"] == 60
    assert band["entity_id"] == "number.staros_SN1_equalizer_band_0"
    toggle = next(s for s in specs if s["node_id"] == "child")
    assert toggle["platform"] == "switch"
    assert toggle["entity_id"] == "switch.staros_SN1_child"


def test_staros_list_not_loaded(connection):
    with patch(
        "custom_components.sberhome.websocket_api.staros.get_coordinator",
        return_value=None,
    ):
        ws_staros_list(MagicMock(), connection, {"id": 8})
    connection.send_error.assert_called_once()
    assert connection.send_result.call_count == 0


# ----- sberhome/staros/dump (сырой дамп дерева настроек) -----
@pytest.mark.asyncio
async def test_staros_dump_returns_raw_tree(connection):
    coord = _coordinator()
    coord.async_dump_staros_raw = AsyncMock(
        return_value=[
            {
                "serial": "SN1",
                "product": "sberboom-r2",
                "name": "Кухня",
                "tree": {"settings": [{"id": "bt", "type": "TOGGLE", "x": 1}]},
            }
        ]
    )
    with patch(
        "custom_components.sberhome.websocket_api.staros.get_coordinator",
        return_value=coord,
    ):
        await ws_staros_dump.__wrapped__(MagicMock(), connection, {"id": 9})

    coord.async_dump_staros_raw.assert_awaited_once_with(None)
    payload = connection.send_result.call_args[0][1]
    assert payload["dump"][0]["tree"]["settings"][0] == {"id": "bt", "type": "TOGGLE", "x": 1}


@pytest.mark.asyncio
async def test_staros_dump_serial_filter(connection):
    coord = _coordinator()
    coord.async_dump_staros_raw = AsyncMock(return_value=[])
    with patch(
        "custom_components.sberhome.websocket_api.staros.get_coordinator",
        return_value=coord,
    ):
        await ws_staros_dump.__wrapped__(MagicMock(), connection, {"id": 10, "serial": "SN1"})

    coord.async_dump_staros_raw.assert_awaited_once_with("SN1")


@pytest.mark.asyncio
async def test_staros_dump_unavailable_channel(connection):
    coord = _coordinator()
    coord.has_staros_settings.return_value = False
    with patch(
        "custom_components.sberhome.websocket_api.staros.get_coordinator",
        return_value=coord,
    ):
        await ws_staros_dump.__wrapped__(MagicMock(), connection, {"id": 11})

    connection.send_error.assert_called_once()
    assert connection.send_result.call_count == 0


@pytest.mark.asyncio
async def test_staros_dump_not_loaded(connection):
    with patch(
        "custom_components.sberhome.websocket_api.staros.get_coordinator",
        return_value=None,
    ):
        await ws_staros_dump.__wrapped__(MagicMock(), connection, {"id": 12})

    connection.send_error.assert_called_once()
    assert connection.send_result.call_count == 0
