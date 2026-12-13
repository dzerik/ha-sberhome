"""Existing TTS entry points now send native speech without touching scenarios."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from custom_components.sberhome.aiosber.dto.device import DeviceDto
from custom_components.sberhome.tts_surrogate import TtsSurrogateService


def coordinator(hass):
    speakers = {
        "speaker1": DeviceDto(id="speaker1", serial_number="SN1", image_set_type="dt_boom"),
        "speaker2": DeviceDto(id="speaker2", serial_number="SN2", image_set_type="dt_boom"),
        "speaker3": DeviceDto(id="speaker3", serial_number="SN3", image_set_type="dt_boom"),
        "lamp": DeviceDto(id="lamp", serial_number="LIGHT", image_set_type="cat_bulb_m"),
    }
    cache = SimpleNamespace(
        get_homes=lambda: [SimpleNamespace(id="home1", name="Home 1")],
        get_all_devices=lambda: speakers,
        device_home_id=lambda uid: "home2" if uid == "speaker3" else "home1",
    )
    scenarios = SimpleNamespace(
        list=AsyncMock(return_value=[]),
        create=AsyncMock(return_value={"id": "legacy"}),
        update=AsyncMock(),
        run=AsyncMock(),
    )
    return SimpleNamespace(
        hass=hass,
        state_cache=cache,
        tts_surrogates={},
        audio=SimpleNamespace(async_speak=AsyncMock()),
        client=SimpleNamespace(scenarios=scenarios),
    )


async def test_pair_is_not_a_speech_destination(hass):
    from custom_components.sberhome.ttc_surrogate.service import TtcSurrogateService
    from custom_components.sberhome.voice_commands import VoiceCommandService
    from tests.stereo_fixtures import snapshot

    coord = coordinator(hass)
    devices = coord.state_cache.get_all_devices()
    devices.clear()
    devices.update(snapshot(U=None, V=None))
    coord.ttc_surrogates = {}
    tts = TtsSurrogateService(coord)
    ttc = TtcSurrogateService(coord)
    for route in (tts, ttc):
        with pytest.raises(ServiceValidationError):
            await route.send("home1", "test", ["L", "P"])
    with pytest.raises(ServiceValidationError):
        await VoiceCommandService(coord).async_send_audio(["P"], b"bad")
    coord.audio.async_speak.assert_not_awaited()
    for action in ("list", "create", "update", "run"):
        getattr(coord.client.scenarios, action).assert_not_awaited()
    await tts.send("home1", "test", None)
    assert coord.audio.async_speak.await_args_list == [
        call("b" * 24, "test"),
        call("a" * 24, "test"),
    ]
    coord.ttc_surrogates["home1"] = "existing"
    await ttc.send("home1", "test", None)
    scenario = coord.client.scenarios.update.await_args.args[1]
    assert [
        t["head_dialog_command_task_data"]["device_id"] for t in scenario["steps"][0]["tasks"]
    ] == ["R", "L"]
    coord.client.scenarios.run.assert_awaited_once()


async def test_existing_tts_service_dispatches_serials_without_cloud_scenario(hass):
    coord = coordinator(hass)
    await TtsSurrogateService(coord).send("home1", "Привет", ["speaker2", "speaker2"])
    assert coord.audio.async_speak.await_args_list == [call("SN2", "Привет")]
    for action in ("list", "create", "update", "run"):
        getattr(coord.client.scenarios, action).assert_not_awaited()


async def test_existing_broadcast_only_speaks_to_speakers_in_selected_home(hass):
    coord = coordinator(hass)
    await TtsSurrogateService(coord).send("home1", "Привет", None)
    assert coord.audio.async_speak.await_args_list == [call("SN1", "Привет"), call("SN2", "Привет")]


@pytest.mark.parametrize("targets", [["unknown"], ["speaker3"], ["lamp"], ["speaker1", "unknown"]])
async def test_invalid_native_targets_send_nothing(hass, targets):
    coord = coordinator(hass)
    with pytest.raises(ServiceValidationError):
        await TtsSurrogateService(coord).send("home1", "hello", targets)
    coord.audio.async_speak.assert_not_awaited()


async def test_native_tts_preserves_jinja_rendering(hass):
    coord = coordinator(hass)
    await TtsSurrogateService(coord).send("home1", "Температура {{ 20 + 2 }}", ["speaker1"])
    coord.audio.async_speak.assert_awaited_once_with("SN1", "Температура 22")


async def test_native_tts_without_transport_reports_error_without_fallback(hass):
    coord = coordinator(hass)
    coord.audio = None
    with pytest.raises(HomeAssistantError):
        await TtsSurrogateService(coord).send("home1", "hello", ["speaker1"])
    coord.client.scenarios.create.assert_not_awaited()


async def test_native_tts_missing_serial_validates_all_targets_before_send(hass):
    coord = coordinator(hass)
    devices = coord.state_cache.get_all_devices()
    devices["speaker2"] = replace(devices["speaker2"], serial_number=None)
    with pytest.raises(ServiceValidationError):
        await TtsSurrogateService(coord).send("home1", "hello", ["speaker1", "speaker2"])
    coord.audio.async_speak.assert_not_awaited()


@pytest.mark.parametrize("message", ["", " \n", "x" * 1001, None])
async def test_invalid_messages_never_reach_transport(hass, message):
    coord = coordinator(hass)
    with pytest.raises(ServiceValidationError):
        await TtsSurrogateService(coord).send("home1", message, ["speaker1"])
    coord.audio.async_speak.assert_not_awaited()


async def test_bad_template_does_not_send(hass):
    coord = coordinator(hass)
    with pytest.raises(ServiceValidationError) as raised:
        await TtsSurrogateService(coord).send("home1", "{{ broken", ["speaker1"])
    assert raised.value.translation_key == "message_template_error"
    coord.audio.async_speak.assert_not_awaited()


async def test_home_without_speakers_and_legacy_ensure(hass):
    coord = coordinator(hass)
    service = TtsSurrogateService(coord)
    assert await service.get_surrogate_id("home1") is None
    with pytest.raises(HomeAssistantError):
        await service.get_surrogate_id("empty")
    with pytest.raises(HomeAssistantError):
        await service.send("empty", "hello", None)
    coord.client.scenarios.create.assert_not_awaited()


async def test_native_transport_error_is_translated_without_scenario_fallback(hass):
    from custom_components.sberhome.audio import AudioError

    coord = coordinator(hass)
    coord.audio.async_speak.side_effect = AudioError("speech_unavailable")
    with pytest.raises(HomeAssistantError) as raised:
        await TtsSurrogateService(coord).send("home1", "hello", ["speaker1"])
    assert raised.value.translation_key == "speech_unavailable"
    coord.client.scenarios.run.assert_not_awaited()
