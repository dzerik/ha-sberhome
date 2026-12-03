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


@pytest.mark.parametrize("protocol_error", [False, True])
async def test_voice_failure_logs_safe_type_and_site_only(
    voice_audio_setup, caplog, protocol_error
):
    from custom_components.sberhome.aiosber.sbercast import CastProtocolError

    manager, _, _, _, _ = voice_audio_setup
    secret = "private-token-and-audio-text"
    failure = CastProtocolError(secret) if protocol_error else RuntimeError(secret)
    send = AsyncMock(side_effect=failure)
    manager._session_factory = lambda *args: type(
        "VoiceSession", (), {"async_send_voice": send, "async_close": AsyncMock()}
    )()
    with pytest.raises(AudioError, match="voice_unavailable"):
        await manager.async_send_voice("SN1", bytes(640))
    assert "Local speech delivery failed:" in caplog.text
    assert type(failure).__name__ in caplog.text
    assert secret not in caplog.text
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


async def test_voice_refuses_to_interrupt_active_audio_stream(voice_audio_setup):
    manager, _, backend, _, _ = voice_audio_setup
    streaming = asyncio.create_task(asyncio.Event().wait())
    manager._tasks["SN1"] = streaming
    backend.async_devices.reset_mock()
    try:
        with pytest.raises(AudioError, match="voice_busy"):
            await manager.async_send_voice("SN1", bytes(640))
        backend.async_devices.assert_not_awaited()
        assert not streaming.done()
    finally:
        manager._tasks.pop("SN1")
        streaming.cancel()
        await asyncio.gather(streaming, return_exceptions=True)
        await manager.async_close()


async def test_probe_waits_for_voice_to_finish(voice_audio_setup):
    manager, entry, _, _, _ = voice_audio_setup
    await manager.async_refresh_devices()
    manager.hass.config_entries.async_update_entry(entry, options={"audio_output": {"SN1": True}})
    entered, release = asyncio.Event(), asyncio.Event()
    events = []

    class Session:
        async def async_send_voice(self, pcm):
            events.append("voice-start")
            entered.set()
            await release.wait()
            events.append("voice-end")

        async def async_probe(self):
            events.append("probe")

        async def async_close(self):
            pass

    manager._session_factory = lambda *args: Session()
    sending = asyncio.create_task(manager.async_send_voice("SN1", bytes(640)))
    await entered.wait()
    probing = asyncio.create_task(manager._prepare("SN1"))
    await asyncio.sleep(0)
    assert events == ["voice-start"]
    release.set()
    await sending
    await probing
    assert events == ["voice-start", "voice-end", "probe"]
    await manager.async_close()


@pytest.mark.parametrize("failure", ["auth", "network", "closed"])
async def test_voice_preflight_maps_unavailable_transport_safely(voice_audio_setup, failure):
    from custom_components.sberhome.aiosber.exceptions import AuthError

    manager, _, backend, _, _ = voice_audio_setup
    if failure == "closed":
        manager._closed = True
    elif failure == "auth":
        backend.async_devices.side_effect = AuthError("private token")
    else:
        manager.resolver = AsyncMock(side_effect=RuntimeError("private address"))
    expected = "audio_auth_required" if failure == "auth" else "voice_unavailable"
    with pytest.raises(AudioError, match=expected):
        await manager.async_validate_voice_targets(["SN1"])
    manager._closed = False
    await manager.async_close()


async def test_voice_preflight_accepts_speaker_without_companion(voice_audio_setup):
    manager, _, _, _, _ = voice_audio_setup
    await manager.async_validate_voice_targets(["SN1", "SN1"])
    await manager.async_close()
