"""The automation action preserves explicit targets and selected TTS options."""

from unittest.mock import AsyncMock, MagicMock

import pytest
import voluptuous as vol

from .test_services_tts_ttc import _call, _handlers, _make_hass


async def test_voice_action_routes_all_arguments_to_voice_service():
    coord = MagicMock()
    coord.voice_service.async_send_text = AsyncMock(return_value={"ok": True, "results": []})
    action = _handlers(_make_hass(coord))["voice_send"]
    result = await action(
        _call(
            message="time?",
            device_ids=["speaker"],
            tts_entity_id="tts.piper",
            language="ru_RU",
            tts_options={"voice": "test"},
        )
    )
    assert result == {"ok": True, "results": []}
    assert coord.voice_service.async_send_text.await_args.args == (["speaker"], "time?")
    assert coord.voice_service.async_send_text.await_args.kwargs == {
        "tts_entity_id": "tts.piper",
        "language": "ru_RU",
        "tts_options": {"voice": "test"},
    }


@pytest.mark.parametrize("devices", [None, []])
def test_voice_action_schema_never_defaults_to_broadcast(devices):
    from custom_components.sberhome.runtime.services import VOICE_SEND_SCHEMA

    data = {"message": "time?"}
    if devices is not None:
        data["device_ids"] = devices
    with pytest.raises(vol.Invalid):
        VOICE_SEND_SCHEMA(data)
