"""Voice delivery validates the complete target set before any side effect."""

from __future__ import annotations

import asyncio
import io
import wave
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError

from .tts_surrogate.test_service import coordinator


def audio_file() -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        writer.writeframes(b"\x01\x00" * 320)
    return output.getvalue()


def setup(hass):
    from custom_components.sberhome.audio.voice_commands import VoiceCommandService

    coord = coordinator(hass)
    coord.audio.backend = object()
    coord.audio.async_validate_voice_targets = AsyncMock()
    coord.audio.async_send_voice = AsyncMock(
        return_value=SimpleNamespace(
            status=3,
            samples_sent=320,
            packets_sent=1,
        )
    )
    return coord, VoiceCommandService(coord)


async def test_recording_is_decoded_once_and_delivered_to_owned_serial(hass):
    coord, service = setup(hass)
    result = await service.async_send_audio(["speaker1", "speaker1"], audio_file(), home_id="home1")
    assert result["ok"] is True
    assert result["results"] == [
        {"device_id": "speaker1", "ok": True, "status": 3, "samples_sent": 320, "packets_sent": 1}
    ]
    assert len(coord.audio.async_send_voice.await_args.args[1]) == (320 + 27200) * 2
    assert coord.audio.async_send_voice.await_args.args[0] == "SN1"


@pytest.mark.parametrize(
    "targets",
    [[], ["unknown"], ["speaker1", "lamp"], ["speaker1", "speaker3"], [None], ["speaker1"] * 11],
)
async def test_invalid_or_cross_home_selection_sends_nothing(hass, targets):
    coord, service = setup(hass)
    with pytest.raises(ServiceValidationError) as raised:
        await service.async_send_audio(targets, audio_file(), home_id="home1")
    assert raised.value.translation_key == "voice_invalid_target"
    coord.audio.async_send_voice.assert_not_awaited()


async def test_missing_serial_is_rejected_before_tts(hass):
    coord, service = setup(hass)
    devices = coord.state_cache.get_all_devices()
    devices["speaker2"] = replace(devices["speaker2"], serial_number="")
    with patch(
        "custom_components.sberhome.audio.voice_commands.async_synthesize", new_callable=AsyncMock
    ) as synth:
        with pytest.raises(ServiceValidationError):
            await service.async_send_text(["speaker1", "speaker2"], "hello")
        synth.assert_not_awaited()
    coord.audio.async_send_voice.assert_not_awaited()


async def test_tts_text_renders_template_and_uses_selected_engine(hass):
    coord, service = setup(hass)
    with patch(
        "custom_components.sberhome.audio.voice_commands.async_synthesize",
        new_callable=AsyncMock,
        return_value=audio_file(),
    ) as synth:
        result = await service.async_send_text(
            ["speaker1"], "{{ 2 + 2 }}", tts_entity_id="tts.piper", language="ru_RU"
        )
    assert result["ok"] is True
    assert synth.await_args.args[1] == "4"
    assert synth.await_args.kwargs == {"engine": "tts.piper", "language": "ru_RU", "options": None}
    coord.audio.async_send_voice.assert_awaited_once()


async def test_tts_unavailable_does_not_fall_back_to_scenario_or_native_speech(hass):
    coord, service = setup(hass)
    with pytest.raises(HomeAssistantError):
        await service.async_send_text(["speaker1"], "hello", tts_entity_id="tts.missing")
    coord.audio.async_send_voice.assert_not_awaited()
    coord.audio.async_speak.assert_not_awaited()
    coord.client.scenarios.run.assert_not_awaited()


async def test_unload_cancels_pending_synthesis_before_audio_delivery(hass):
    coord, service = setup(hass)
    started = asyncio.Event()

    async def synthesize(*args, **kwargs):
        started.set()
        await asyncio.Event().wait()

    with patch(
        "custom_components.sberhome.audio.voice_commands.async_synthesize", side_effect=synthesize
    ):
        sending = asyncio.create_task(service.async_send_text(["speaker1"], "hello"))
        await started.wait()
        await service.async_close()
        with pytest.raises(asyncio.CancelledError):
            await sending
    coord.audio.async_send_voice.assert_not_awaited()
    with pytest.raises(HomeAssistantError):
        await service.async_send_audio(["speaker1"], audio_file())


@pytest.fixture
async def configured_tts(hass, tmp_path):
    """Use HA's real TTS pipeline with a local, deterministic voice provider."""
    from homeassistant.components.tts import TextToSpeechEntity
    from homeassistant.components.tts.const import DATA_COMPONENT, DATA_TTS_MANAGER
    from homeassistant.components.tts.legacy import Provider
    from homeassistant.setup import async_setup_component

    class LocalVoice(TextToSpeechEntity):
        _attr_name = "Local Voice"
        _attr_default_language = "en_US"
        _attr_supported_languages = ["en_US", "ru_RU"]
        _attr_supported_options = ["voice"]

        def __init__(self):
            self.requests = []
            self.failure = None

        async def async_get_tts_audio(self, message, language, options):
            self.requests.append((message, language, options))
            if self.failure:
                raise self.failure
            return "wav", audio_file()

    class LegacyVoice(Provider):
        default_language = "de_DE"
        supported_languages = ["de_DE"]

    assert await async_setup_component(hass, "tts", {"tts": [{"cache_dir": str(tmp_path)}]})
    return LocalVoice, LegacyVoice, hass.data[DATA_COMPONENT], hass.data[DATA_TTS_MANAGER]


async def test_tts_status_lists_configured_modern_and_legacy_engines(hass, configured_tts):
    from custom_components.sberhome.audio.voice_commands import tts_engines

    local_type, legacy_type, component, manager = configured_tts
    manager.async_register_legacy_engine("legacy_voice", legacy_type(), {})
    choices, default = tts_engines(hass)
    assert default == "legacy_voice"
    assert choices == [
        {
            "id": "legacy_voice",
            "name": "legacy_voice",
            "available": True,
            "languages": ["de_DE"],
            "default_language": "de_DE",
        }
    ]
    local = local_type()
    await component.async_add_entities([local])
    hass.states.async_set(local.entity_id, "unavailable", {"friendly_name": "Office TTS"})
    hass.states.async_set("tts.stale_registry_state", "unavailable")
    choices, default = tts_engines(hass)
    assert default == local.entity_id
    assert {choice["id"]: choice for choice in choices} == {
        "legacy_voice": {
            "id": "legacy_voice",
            "name": "legacy_voice",
            "available": True,
            "languages": ["de_DE"],
            "default_language": "de_DE",
        },
        local.entity_id: {
            "id": local.entity_id,
            "name": "Office TTS",
            "available": False,
            "languages": ["en_US", "ru_RU"],
            "default_language": "en_US",
        },
    }


async def test_synthesis_uses_real_ha_engine_and_disables_disk_cache(hass, configured_tts):
    from pathlib import Path

    from custom_components.sberhome.audio.voice_commands import async_synthesize

    local_type, _, component, manager = configured_tts
    local = local_type()
    await component.async_add_entities([local])
    result = await async_synthesize(
        hass,
        "Сколько времени?",
        engine=local.entity_id,
        language="ru_RU",
        options={"voice": "one", "preferred_format": "wav"},
    )
    assert result == audio_file()
    assert local.requests == [("Сколько времени?", "ru_RU", {"voice": "one"})]
    await hass.async_block_till_done()
    assert not list(Path(manager.cache_dir).iterdir())


async def test_real_tts_provider_failure_is_localized_and_sends_nothing(hass, configured_tts):
    local_type, _, component, _ = configured_tts
    local = local_type()
    local.failure = RuntimeError("Private provider failure detail")
    await component.async_add_entities([local])
    coord, service = setup(hass)

    with pytest.raises(HomeAssistantError) as raised:
        await service.async_send_text(["speaker1"], "hello", tts_entity_id=local.entity_id)

    assert raised.value.translation_domain == "sberhome"
    assert raised.value.translation_key == "voice_tts_unavailable"
    assert "Private provider failure detail" not in str(raised.value)
    coord.audio.async_send_voice.assert_not_awaited()


@pytest.mark.parametrize(
    "message",
    [None, " \n", "x" * 4001, "{{ broken", "{{ '' }}", "{{ 'x' * 1001 }}"],
    ids=[
        "non-string",
        "blank",
        "input-too-long",
        "broken-template",
        "empty-render",
        "render-too-long",
    ],
)
async def test_invalid_text_fails_before_synthesis_or_delivery(hass, message):
    coord, service = setup(hass)
    with (
        patch(
            "custom_components.sberhome.audio.voice_commands.async_synthesize",
            new_callable=AsyncMock,
        ) as synth,
        pytest.raises(ServiceValidationError) as raised,
    ):
        await service.async_send_text(["speaker1"], message)
    assert raised.value.translation_key == "voice_invalid_message"
    synth.assert_not_awaited()
    coord.audio.async_send_voice.assert_not_awaited()


@pytest.mark.parametrize("missing_manager", [True, False], ids=["no-manager", "no-backend"])
async def test_missing_audio_authority_is_reported_before_synthesis(hass, missing_manager):
    coord, service = setup(hass)
    if missing_manager:
        coord.audio = None
    else:
        coord.audio.backend = None
    with (
        patch(
            "custom_components.sberhome.audio.voice_commands.async_synthesize",
            new_callable=AsyncMock,
            return_value=audio_file(),
        ) as synth,
        pytest.raises(HomeAssistantError) as raised,
    ):
        await service.async_send_text(["speaker1"], "What time is it?")
    assert raised.value.translation_key == "audio_auth_required"
    synth.assert_not_awaited()


async def test_invalid_audio_is_reported_before_delivery(hass):
    coord, service = setup(hass)
    with pytest.raises(ServiceValidationError) as raised:
        await service.async_send_audio(["speaker1"], b"bad audio")
    assert raised.value.translation_key == "voice_invalid_audio"
    coord.audio.async_send_voice.assert_not_awaited()


async def test_partial_delivery_retains_success_and_safe_device_error(hass):
    from custom_components.sberhome.audio.manager import AudioError

    coord, service = setup(hass)

    async def deliver(serial, pcm):
        if serial == "SN2":
            raise AudioError("audio_certificate_mismatch")
        return SimpleNamespace(status=3, samples_sent=len(pcm) // 2, packets_sent=86)

    coord.audio.async_send_voice.side_effect = deliver
    result = await service.async_send_audio(["speaker2", "speaker1"], audio_file(), home_id="home1")
    assert result == {
        "ok": False,
        "results": [
            {"device_id": "speaker2", "ok": False, "error": "audio_certificate_mismatch"},
            {
                "device_id": "speaker1",
                "ok": True,
                "status": 3,
                "samples_sent": 27520,
                "packets_sent": 86,
            },
        ],
    }


async def test_delivery_timeout_cancels_pending_synthesis(hass):
    coord, service = setup(hass)
    synth_canceled = asyncio.Event()

    async def synthesize(*args, **kwargs):
        try:
            await asyncio.Event().wait()
        finally:
            synth_canceled.set()

    deadline = asyncio.timeout(0)
    with (
        patch(
            "custom_components.sberhome.audio.voice_commands.async_synthesize",
            side_effect=synthesize,
        ),
        patch(
            "custom_components.sberhome.audio.voice_commands.asyncio.timeout", return_value=deadline
        ),
        pytest.raises(HomeAssistantError) as raised,
    ):
        await service.async_send_text(["speaker1"], "What time is it?")
    assert raised.value.translation_key == "voice_timeout"
    assert synth_canceled.is_set()
    coord.audio.async_send_voice.assert_not_awaited()


async def test_repeatedly_cancelled_close_waits_for_active_command_cleanup(hass):
    coord, service = setup(hass)
    synthesis_started = asyncio.Event()
    cleanup_started = asyncio.Event()
    cleanup_allowed = asyncio.Event()
    cleanup_finished = asyncio.Event()

    async def synthesize(*args, **kwargs):
        synthesis_started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleanup_started.set()
            await cleanup_allowed.wait()
            cleanup_finished.set()

    with patch(
        "custom_components.sberhome.audio.voice_commands.async_synthesize", side_effect=synthesize
    ):
        sending = asyncio.create_task(service.async_send_text(["speaker1"], "What time is it?"))
        await synthesis_started.wait()
        closing = asyncio.create_task(service.async_close())
        await cleanup_started.wait()
        try:
            closing.cancel()
            await asyncio.sleep(0)
            assert not closing.done()
            closing.cancel()
            await asyncio.sleep(0)
        finally:
            cleanup_allowed.set()
        with pytest.raises(asyncio.CancelledError):
            await closing
        with pytest.raises(asyncio.CancelledError):
            await sending
    closing_again = asyncio.create_task(service.async_close())
    assert (await asyncio.gather(closing_again, return_exceptions=True)) == [None]
    assert cleanup_finished.is_set()
    coord.audio.async_send_voice.assert_not_awaited()


async def test_hanging_speaker_does_not_hide_successful_delivery(hass):
    coord, service = setup(hass)
    cancelled = asyncio.Event()
    timeout = asyncio.timeout

    async def deliver(serial, pcm):
        if serial == "SN2":
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        return SimpleNamespace(status=3, samples_sent=27520, packets_sent=86)

    coord.audio.async_send_voice.side_effect = deliver
    with patch(
        "custom_components.sberhome.audio.voice_commands.asyncio.timeout",
        side_effect=lambda _: timeout(0.1),
    ):
        result = await service.async_send_audio(["speaker1", "speaker2"], audio_file())
    assert cancelled.is_set()
    assert result == {
        "ok": False,
        "results": [
            {
                "device_id": "speaker1",
                "ok": True,
                "status": 3,
                "samples_sent": 27520,
                "packets_sent": 86,
            },
            {"device_id": "speaker2", "ok": False, "error": "voice_timeout"},
        ],
    }


async def test_multiple_ids_for_one_serial_report_each_recipient_without_replaying(hass):
    coord, service = setup(hass)
    devices = coord.state_cache.get_all_devices()
    devices["speaker2"] = replace(devices["speaker2"], serial_number="SN1")

    result = await service.async_send_audio(["speaker1", "speaker2"], audio_file())

    coord.audio.async_send_voice.assert_awaited_once()
    assert coord.audio.async_send_voice.await_args.args[0] == "SN1"
    assert result == {
        "ok": True,
        "results": [
            {
                "device_id": "speaker1",
                "ok": True,
                "status": 3,
                "samples_sent": 320,
                "packets_sent": 1,
            },
            {
                "device_id": "speaker2",
                "ok": True,
                "status": 3,
                "samples_sent": 320,
                "packets_sent": 1,
            },
        ],
    }


async def test_coexistence_preflight_fails_before_external_synthesis(hass):
    from custom_components.sberhome.audio.manager import AudioError

    coord, service = setup(hass)
    coord.audio.async_validate_voice_targets.side_effect = AudioError("voice_update_required")
    with (
        patch(
            "custom_components.sberhome.audio.voice_commands.async_synthesize",
            new_callable=AsyncMock,
        ) as synth,
        pytest.raises(ServiceValidationError) as raised,
    ):
        await service.async_send_text(["speaker1"], "private command", tts_entity_id="tts.piper")
    assert raised.value.translation_key == "voice_update_required"
    synth.assert_not_awaited()
    coord.audio.async_send_voice.assert_not_awaited()
