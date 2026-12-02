"""Native speech reuses trust/discovery without requiring the streaming feature."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from custom_components.sberhome.audio import AudioError

from .test_audio_runtime import audio_setup  # noqa: F401


@pytest.fixture
def native_audio_setup(request):
    return request.getfixturevalue("audio_setup")


async def test_native_speech_without_audio_option_does_not_use_codec(native_audio_setup):
    manager, entry, backend, sessions, codecs = native_audio_setup
    speech = AsyncMock()
    manager._session_factory = lambda *args: type(
        "SpeechSession", (), {"async_speak": speech, "async_close": AsyncMock()}
    )()
    manager._codec_probe = lambda: False
    await manager.async_speak("SN1", "hello")
    speech.assert_awaited_once_with("hello")
    assert not entry.options.get("audio_output")
    assert not codecs
    await manager.async_close()


async def test_native_speech_unload_cancels_and_joins_before_backend_close(native_audio_setup):
    manager, _, backend, _, _ = native_audio_setup
    entered = asyncio.Event()
    events = []

    class SpeechSession:
        async def async_speak(self, message):
            entered.set()
            await asyncio.Event().wait()

        async def async_close(self):
            events.append("session closed")

    async def close_backend():
        events.append("backend closed")

    manager._session_factory = lambda *args: SpeechSession()
    backend.async_close = close_backend
    task = asyncio.create_task(manager.async_speak("SN1", "hello"))
    await entered.wait()
    await manager.async_close()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert events == ["session closed", "backend closed"]


async def test_native_speech_closed_owner_sends_nothing(native_audio_setup):
    manager, _, backend, sessions, _ = native_audio_setup
    await manager.async_close()
    backend.async_devices.reset_mock()
    with pytest.raises(AudioError):
        await manager.async_speak("SN1", "hello")
    backend.async_devices.assert_not_awaited()
    assert not sessions
