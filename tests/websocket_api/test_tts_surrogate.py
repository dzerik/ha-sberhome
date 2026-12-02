"""Tests for sberhome/tts_surrogate/* WS endpoints."""

from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.sberhome.websocket_api.tts_surrogate import (
    ws_ensure_tts_surrogate,
    ws_status_tts_surrogate,
    ws_test_tts_surrogate,
)


def _make_hass_with_coord(homes, devices=None, surrogates=None, sber_scenarios=None):
    coord = MagicMock()
    coord.state_cache.get_homes.return_value = homes
    coord.state_cache.get_all_devices.return_value = devices or {}
    coord.state_cache.device_home_id = MagicMock(return_value=None)
    coord.tts_surrogates = surrogates or {}
    coord.tts_service.get_surrogate_id = AsyncMock(return_value=None)
    coord.tts_service.send = AsyncMock()
    coord.client.scenarios.create = AsyncMock(return_value={"id": "any"})
    # status endpoint делает authoritative discovery через scenarios.list()
    # вместо доверия cache — default пустой list (surrogate не существует).
    coord.client.scenarios.list = AsyncMock(return_value=sber_scenarios or [])

    hass = MagicMock()
    hass.data = {"sberhome": {}}
    entry = MagicMock()
    entry.runtime_data = coord
    hass.config_entries.async_loaded_entries.return_value = [entry]
    return hass, coord


@pytest.mark.asyncio
async def test_status_returns_native_mode_without_listing_scenarios():
    home = MagicMock(id="home-1")
    home.name = "Мой дом"
    hass, coord = _make_hass_with_coord(homes=[home])
    connection = MagicMock()
    await ws_status_tts_surrogate.__wrapped__(hass, connection, {"id": 1})
    result = connection.send_result.call_args.args[1]
    assert result["mode"] == "native"
    assert result["homes"] == [
        {
            "home_id": "home-1",
            "name": "Мой дом",
            "scenario_id": None,
            "mode": "native",
            "speakers": [],
        }
    ]
    coord.client.scenarios.list.assert_not_awaited()


@pytest.mark.asyncio
async def test_status_does_not_use_or_delete_old_scenario():
    home = MagicMock(id="home-1")
    home.name = "Мой дом"
    hass, coord = _make_hass_with_coord(homes=[home], surrogates={"home-1": "legacy"})
    connection = MagicMock()
    await ws_status_tts_surrogate.__wrapped__(hass, connection, {"id": 1})
    assert connection.send_result.call_args.args[1]["homes"][0]["scenario_id"] is None
    assert coord.tts_surrogates == {"home-1": "legacy"}
    coord.client.scenarios.list.assert_not_awaited()


@pytest.mark.asyncio
async def test_native_status_is_independent_of_scenario_api_availability():
    home = MagicMock(id="home-1")
    home.name = "X"
    hass, coord = _make_hass_with_coord(homes=[home])
    coord.client.scenarios.list.side_effect = RuntimeError("network")
    connection = MagicMock()
    await ws_status_tts_surrogate.__wrapped__(hass, connection, {"id": 1})
    assert connection.send_result.call_args.args[1]["mode"] == "native"
    coord.client.scenarios.list.assert_not_awaited()


@pytest.mark.asyncio
async def test_status_no_entry_returns_empty_homes():
    hass = MagicMock()
    hass.data = {}
    hass.config_entries.async_loaded_entries.return_value = []
    connection = MagicMock()
    await ws_status_tts_surrogate.__wrapped__(hass, connection, {"id": 1, "type": "x"})
    connection.send_result.assert_called_once()
    assert connection.send_result.call_args.args[1] == {"homes": []}


@pytest.mark.asyncio
async def test_legacy_ensure_returns_native_mode_without_scenario():
    home = MagicMock()
    home.id = "home-1"
    home.name = "X"
    hass, coord = _make_hass_with_coord(homes=[home])
    connection = MagicMock()
    msg = {"id": 7, "type": "sberhome/tts_surrogate/ensure", "home_id": "home-1"}
    await ws_ensure_tts_surrogate.__wrapped__(hass, connection, msg)
    connection.send_result.assert_called_once()
    result = connection.send_result.call_args.args[1]
    assert result["ok"] is True
    assert result["scenario_id"] is None
    assert result["mode"] == "native"
    coord.client.scenarios.create.assert_not_awaited()


@pytest.mark.asyncio
async def test_test_endpoint_runs_send_and_measures_latency():
    home = MagicMock()
    home.id = "home-1"
    home.name = "X"
    hass, coord = _make_hass_with_coord(homes=[home])
    connection = MagicMock()
    msg = {
        "id": 9,
        "type": "sberhome/tts_surrogate/test",
        "home_id": "home-1",
        "message": "Привет",
        "device_ids": ["spk-1"],
    }
    await ws_test_tts_surrogate.__wrapped__(hass, connection, msg)
    coord.tts_service.send.assert_awaited_once_with("home-1", "Привет", ["spk-1"])
    connection.send_result.assert_called_once()
    result = connection.send_result.call_args.args[1]
    assert result["ok"] is True
    assert "latency_ms" in result


@pytest.mark.asyncio
async def test_test_endpoint_returns_error_on_exception():
    home = MagicMock()
    home.id = "home-1"
    home.name = "X"
    hass, coord = _make_hass_with_coord(homes=[home])
    coord.tts_service.send = AsyncMock(side_effect=RuntimeError("Sber unavailable"))
    connection = MagicMock()
    msg = {
        "id": 10,
        "type": "sberhome/tts_surrogate/test",
        "home_id": "home-1",
        "message": "x",
    }
    await ws_test_tts_surrogate.__wrapped__(hass, connection, msg)
    connection.send_result.assert_called_once()
    result = connection.send_result.call_args.args[1]
    assert result["ok"] is False
    assert "Sber unavailable" in result["error"]
