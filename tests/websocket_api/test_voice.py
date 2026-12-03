"""Voice panel sends only bounded audio and owned explicit speaker targets."""

import base64
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError


def objects():
    coord = MagicMock()
    coord.state_cache.get_homes.return_value = []
    coord.voice_service.async_send_text = AsyncMock(return_value={"ok": True, "results": []})
    coord.voice_service.async_send_audio = AsyncMock(return_value={"ok": True, "results": []})
    return coord, MagicMock()


async def test_status_without_integration_has_empty_choices(hass):
    from custom_components.sberhome.websocket_api.voice import ws_voice_status

    connection = MagicMock()
    with patch("custom_components.sberhome.websocket_api.voice.get_coordinator", return_value=None):
        await ws_voice_status.__wrapped__(hass, connection, {"id": 1})
    result = connection.send_result.call_args.args[1]
    assert result["loaded"] is False and result["homes"] == []
    assert result["tts_engines"] == [] and result["limits"]["record_seconds"] == 28


async def test_text_selection_and_engine_reach_service(hass):
    from custom_components.sberhome.websocket_api.voice import ws_voice_send_text

    coord, connection = objects()
    with patch(
        "custom_components.sberhome.websocket_api.voice.get_coordinator", return_value=coord
    ):
        await ws_voice_send_text.__wrapped__(
            hass,
            connection,
            {
                "id": 2,
                "home_id": "h",
                "device_ids": ["s"],
                "message": "time?",
                "tts_entity_id": "tts.piper",
                "language": "ru_RU",
            },
        )
    assert coord.voice_service.async_send_text.await_args.args == (["s"], "time?")
    assert coord.voice_service.async_send_text.await_args.kwargs == {
        "home_id": "h",
        "tts_entity_id": "tts.piper",
        "language": "ru_RU",
        "tts_options": None,
    }
    assert connection.send_result.call_args.args == (2, {"ok": True, "results": []})


async def test_audio_is_base64_decoded_before_delivery(hass):
    from custom_components.sberhome.websocket_api.voice import ws_voice_send_audio

    coord, connection = objects()
    with patch(
        "custom_components.sberhome.websocket_api.voice.get_coordinator", return_value=coord
    ):
        await ws_voice_send_audio.__wrapped__(
            hass,
            connection,
            {
                "id": 3,
                "home_id": "h",
                "device_ids": ["s"],
                "audio_base64": base64.b64encode(b"real-file-bytes").decode(),
            },
        )
    assert coord.voice_service.async_send_audio.await_args.args == (["s"], b"real-file-bytes")
    assert coord.voice_service.async_send_audio.await_args.kwargs == {"home_id": "h"}


@pytest.mark.parametrize(
    "encoded", ["!invalid!", "", "x" * (2796204 + 1)], ids=["invalid", "empty", "over-bound"]
)
async def test_invalid_upload_never_reaches_service(hass, encoded):
    from custom_components.sberhome.websocket_api.voice import ws_voice_send_audio

    coord, connection = objects()
    with patch(
        "custom_components.sberhome.websocket_api.voice.get_coordinator", return_value=coord
    ):
        await ws_voice_send_audio.__wrapped__(
            hass,
            connection,
            {"id": 4, "home_id": "h", "device_ids": ["s"], "audio_base64": encoded},
        )
    coord.voice_service.async_send_audio.assert_not_awaited()
    connection.send_error.assert_called_once()


async def test_delivery_error_is_translated(hass):
    from custom_components.sberhome.websocket_api.voice import ws_voice_send_text

    coord, connection = objects()
    coord.voice_service.async_send_text.side_effect = HomeAssistantError(
        translation_domain="sberhome", translation_key="voice_unavailable"
    )
    with patch(
        "custom_components.sberhome.websocket_api.voice.get_coordinator", return_value=coord
    ):
        await ws_voice_send_text.__wrapped__(
            hass, connection, {"id": 5, "home_id": "h", "device_ids": ["s"], "message": "time?"}
        )
    connection.send_result.assert_not_called()
    assert connection.send_error.call_args.kwargs["translation_key"] == "voice_unavailable"


@pytest.fixture
def live_voice_panel(hass, panel, monkeypatch):
    """Use the registered HA websocket with real validation and a fake speaker transport."""
    from custom_components.sberhome.websocket_api import async_setup_websocket_api

    from ..test_voice_commands import setup

    coord, service = setup(hass)
    coord.voice_service = service
    monkeypatch.setattr(
        "custom_components.sberhome.websocket_api.voice.get_coordinator", lambda _: coord
    )
    async_setup_websocket_api(hass)
    return panel, coord


@pytest.mark.parametrize("authorized", [True, False])
async def test_loaded_status_groups_speakers_and_reports_unavailable_recipients(
    live_voice_panel, authorized
):
    from dataclasses import replace
    from types import SimpleNamespace

    from custom_components.sberhome.aiosber.dto.device import NameDto
    from custom_components.sberhome.aiosber.dto.values import AttributeValueDto

    panel, coord = live_voice_panel
    if not authorized:
        coord.audio.backend = None
    coord.state_cache.get_homes = lambda: [
        SimpleNamespace(id="home1", name="Home One"),
        SimpleNamespace(id="home2", name=None),
    ]
    devices = coord.state_cache.get_all_devices()
    devices["speaker1"] = replace(devices["speaker1"], name=NameDto(name="Kitchen"))
    devices["speaker2"] = replace(
        devices["speaker2"], reported_state=[AttributeValueDto.of_bool("online", False)]
    )
    devices["speaker3"] = replace(
        devices["speaker3"],
        serial_number="",
        reported_state=[AttributeValueDto.of_bool("online", True)],
    )

    response = await panel("voice/status")
    assert response["success"], response
    result = response["result"]
    assert result["loaded"] is True
    assert result["homes"] == [
        {
            "home_id": "home1",
            "name": "Home One",
            "speakers": [
                {"id": "speaker1", "name": "Kitchen", "online": None, "available": authorized},
                {"id": "speaker2", "name": "speaker2", "online": False, "available": False},
            ],
        },
        {
            "home_id": "home2",
            "name": "",
            "speakers": [
                {"id": "speaker3", "name": "speaker3", "online": True, "available": False},
            ],
        },
    ]
    assert result["tts_engines"] == []
    assert result["default_tts_engine"] is None


async def test_cross_home_text_is_rejected_by_registered_websocket_before_synthesis(
    live_voice_panel,
):
    panel, coord = live_voice_panel
    with patch(
        "custom_components.sberhome.voice_commands.async_synthesize", new_callable=AsyncMock
    ) as synth:
        response = await panel(
            "voice/send_text",
            home_id="home1",
            device_ids=["speaker1", "speaker3"],
            message="What time is it?",
        )
    assert response["success"] is False
    assert response["error"]["code"] == "voice_error"
    assert response["error"]["translation_domain"] == "sberhome"
    assert response["error"]["translation_key"] == "voice_invalid_target"
    synth.assert_not_awaited()
    coord.audio.async_send_voice.assert_not_awaited()


async def test_registered_websocket_checks_decoded_size_even_when_base64_fits(live_voice_panel):
    panel, coord = live_voice_panel
    # 2 MiB and 2 MiB + 1 byte take the same number of base64 characters.
    oversized = base64.b64encode(bytes(2097153)).decode("ascii")
    assert len(oversized) == 2796204
    with patch.object(
        coord.voice_service, "async_send_audio", wraps=coord.voice_service.async_send_audio
    ) as submit:
        response = await panel(
            "voice/send_audio", home_id="home1", device_ids=["speaker1"], audio_base64=oversized
        )
    assert response["success"] is False
    assert response["error"]["translation_key"] == "voice_invalid_audio"
    submit.assert_not_awaited()


async def test_registered_websocket_reports_safe_decode_failure(live_voice_panel):
    panel, coord = live_voice_panel
    response = await panel(
        "voice/send_audio", home_id="home1", device_ids=["speaker1"], audio_base64="YWJj"
    )
    assert response["success"] is False
    assert response["error"]["code"] == "voice_error"
    assert response["error"]["translation_key"] == "voice_invalid_audio"
    coord.audio.async_send_voice.assert_not_awaited()
