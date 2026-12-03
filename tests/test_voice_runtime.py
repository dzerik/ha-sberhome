"""Voice commands share speech ownership and are cancelled before backend close."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from custom_components.sberhome.audio import AudioError

from .test_audio_runtime import audio_setup  # noqa: F401


@pytest.fixture
def voice_audio_setup(request):
    return request.getfixturevalue("audio_setup")


async def test_voice_does_not_require_audio_opt_in_or_opus(voice_audio_setup):
    manager, entry, _, _, codecs = voice_audio_setup
    result = object()
    send = AsyncMock(return_value=result)
    manager._session_factory = lambda *args: type(
        "VoiceSession",
        (),
        {
            "async_send_voice": send,
            "async_close": AsyncMock(),
        },
    )()
    manager._codec_probe = lambda: False
    assert await manager.async_send_voice("SN1", b"\x01\x00" * 320) is result
    assert send.await_args.args == (b"\x01\x00" * 320,)
    assert not entry.options.get("audio_output")
    assert not codecs
    await manager.async_close()


async def test_invalid_pcm_rejected_before_backend_lookup(voice_audio_setup):
    manager, _, backend, sessions, _ = voice_audio_setup
    backend.async_devices.reset_mock()
    with pytest.raises(AudioError):
        await manager.async_send_voice("SN1", b"odd")
    backend.async_devices.assert_not_awaited()
    assert not sessions
    await manager.async_close()


async def test_unload_joins_voice_cleanup_before_backend_close(voice_audio_setup):
    manager, _, backend, _, _ = voice_audio_setup
    started = asyncio.Event()
    events = []

    class Session:
        async def async_send_voice(self, pcm):
            started.set()
            await asyncio.Event().wait()

        async def async_close(self):
            events.append("session closed")

    async def close_backend():
        events.append("backend closed")

    manager._session_factory = lambda *args: Session()
    backend.async_close = close_backend
    sending = asyncio.create_task(manager.async_send_voice("SN1", bytes(640)))
    await started.wait()
    await manager.async_close()
    with pytest.raises(asyncio.CancelledError):
        await sending
    assert events == ["session closed", "backend closed"]
