"""Native speech reuses trust/discovery without requiring the streaming feature."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from custom_components.sberhome.audio.manager import AudioError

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


@pytest.mark.parametrize("voice", [False, True])
async def test_speech_manager_uses_selected_shared_factory(native_audio_setup, monkeypatch, voice):
    from contextlib import asynccontextmanager

    from custom_components.sberhome.audio import voice_coexistence

    manager, _, _, _, _ = native_audio_setup
    delivered = []
    cleanup = []

    class Channel:
        async def send(self, raw):
            delivered.append(raw)

    channel = Channel()

    async def factory(host, context):
        assert host == "192.0.2.1"
        return channel

    @asynccontextmanager
    async def selected(*args, **kwargs):
        try:
            yield factory
        finally:
            cleanup.append("released")

    class Session:
        def __init__(self, host, device, source, **kwargs):
            self.factory = kwargs.get("ws_factory")

        async def async_speak(self, text):
            assert self.factory is not None, "selected shared factory was dropped"
            ws = await self.factory("192.0.2.1", None)
            await ws.send(b"tts-command")

        async def async_send_voice(self, pcm):
            await self.async_speak("voice")
            return "complete"

        async def async_close(self):
            cleanup.append("session")

    monkeypatch.setattr(voice_coexistence, "async_speech_transport", selected)
    manager._session_factory = Session
    if voice:
        assert await manager.async_send_voice("SN1", bytes(640)) == "complete"
    else:
        await manager.async_speak("SN1", "text")
    assert delivered == [b"tts-command"]
    assert cleanup == ["session", "released"]
    await manager.async_close()


@pytest.mark.parametrize("mismatch", [False, True])
async def test_real_native_session_checks_shared_peer_before_jwt(
    native_audio_setup, monkeypatch, mismatch
):
    from contextlib import asynccontextmanager
    from dataclasses import replace

    from salute_client.cast import wire

    from custom_components.sberhome.audio import voice_coexistence

    from .salute_client.sbercast.test_backend import SOURCE
    from .salute_client.sbercast.test_session import Harness

    manager, _, backend, _, _ = native_audio_setup
    harness = Harness()
    manager._source_id = SOURCE
    manager._session_factory = None
    backend.async_devices.return_value = [replace(harness.device, serial="SN1")]
    if mismatch:
        harness.ws.peer_certificate = b"wrong peer"

    @asynccontextmanager
    async def shared():
        yield harness.ws

    async def controllers(*args, **kwargs):
        from types import SimpleNamespace

        return [SimpleNamespace(async_cast_channel=shared)]

    monkeypatch.setattr(voice_coexistence, "_controllers", controllers)
    if mismatch:
        with pytest.raises(AudioError, match="audio_certificate_mismatch"):
            await manager.async_speak("SN1", "hello")
        assert harness.ws.sent == []
    else:
        await manager.async_speak("SN1", "hello")
        assert len(harness.ws.sent) == 1
        env = wire.fields(harness.ws.sent[0])
        assert env[3] == harness.device.token.encode()
        assert 158 in wire.fields(wire.fields(env[8])[1])
    assert harness.ws.closed
    await manager.async_close()
