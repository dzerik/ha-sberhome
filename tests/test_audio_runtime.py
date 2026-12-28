"""One HA audio owner must keep cancellation, auth and options consistent."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry


@pytest.fixture
def audio_setup(hass):
    from custom_components.sberhome.audio.manager import SpeakerAudioManager

    entry = MockConfigEntry(domain="sberhome", data={"audio_source_id": "sberhome-audio_test"})
    entry.add_to_hass(hass)
    device = SimpleNamespace(serial="SN1", product="sberboom-r2", canonical_id="sberboom-r2_SN1")
    backend = SimpleNamespace(async_devices=AsyncMock(return_value=[device]))
    coord = SimpleNamespace(staros_devices=[], enabled_device_uids=None)
    sessions = []
    codecs = []

    class Session:
        async def async_probe(self):
            pass

        async def async_play(self, frames, *, on_progress=None):
            async for _ in frames:
                if on_progress:
                    on_progress(1)

        async def async_close(self):
            self.closed = True

        closed = False

    class Codec:
        title = "test"
        duration = 60.0

        def __init__(self):
            self.gate = asyncio.Event()
            self.closed = False

        async def __aiter__(self):
            yield b"x" * 160
            await self.gate.wait()

        async def async_aclose(self):
            self.closed = True
            self.gate.set()

    def session_factory(*args):
        session = Session()
        sessions.append(session)
        return session

    def codec_factory(source):
        codec = Codec()
        codecs.append(codec)
        return codec

    manager = SpeakerAudioManager(
        hass,
        entry,
        coord,
        backend=backend,
        resolver=AsyncMock(return_value="192.0.2.1"),
        session_factory=session_factory,
        codec_factory=codec_factory,
        codec_probe=lambda: True,
    )
    return manager, entry, backend, sessions, codecs


async def test_virtual_parent_is_never_an_audio_endpoint(audio_setup):
    from custom_components.sberhome.audio.manager import AudioError
    from tests.stereo_fixtures import snapshot

    manager, _, backend, sessions, _ = audio_setup
    manager.coordinator.devices = snapshot()
    manager.coordinator.stereo_pairs = {"P": object()}
    manager.coordinator.staros_devices = [
        SimpleNamespace(serial_number="cloud-uuid", product="sberboom-r2", name="Cloud"),
    ]
    backend.async_devices.return_value.extend(
        [
            SimpleNamespace(serial="cloud-uuid", product="sberboom-r2"),
            SimpleNamespace(serial="fake", product="stereopair"),
        ]
    )
    await manager.async_refresh_devices()
    assert set(manager.states) == {"SN1"}
    for serial in ("cloud-uuid", "fake"):
        with pytest.raises(AudioError):
            await manager.async_speak(serial, "hello")
    assert not sessions
    await manager.async_close()


async def test_enable_is_silent_and_persists_identity(audio_setup):
    manager, entry, _, sessions, codecs = audio_setup
    await manager.async_refresh_devices()
    await manager.async_configure("SN1", True)
    assert entry.options["audio_output"]["SN1"] is True
    assert manager.status("SN1")["devices"][0]["available"] is True
    assert manager.status("SN1")["devices"][0]["state"] == "idle"
    assert codecs == []
    assert sessions[0].closed
    await manager.async_close()


async def test_replace_and_disable_close_every_source(audio_setup):
    manager, entry, _, sessions, codecs = audio_setup
    await manager.async_refresh_devices()
    await manager.async_configure("SN1", True)
    await manager.async_play("SN1", "https://example.test/one.mp3")
    assert manager.status("SN1")["devices"][0]["state"] == "playing"
    await manager.async_play("SN1", "https://example.test/two.mp3")
    assert codecs[0].closed and sessions[1].closed
    await manager.async_configure("SN1", False)
    assert codecs[1].closed and sessions[2].closed
    assert entry.options["audio_output"]["SN1"] is False
    assert manager.status("SN1")["devices"][0]["available"] is False
    await manager.async_close()


async def test_unsafe_source_does_not_replace_active_audio(audio_setup):
    from custom_components.sberhome.audio.manager import AudioError

    manager, _, _, _, codecs = audio_setup
    await manager.async_refresh_devices()
    await manager.async_configure("SN1", True)
    await manager.async_play("SN1", "https://example.test/one.mp3")
    for url in ("file:///etc/passwd", "ftp://example.test/a", "https://user:secret@example.test/a"):
        with pytest.raises(AudioError, match="audio_invalid_source"):
            await manager.async_play("SN1", url)
    assert not codecs[0].closed
    await manager.async_close()
    assert codecs[0].closed


async def test_missing_auth_does_not_mutate_configuration(hass):
    from custom_components.sberhome.audio.manager import AudioError, SpeakerAudioManager

    entry = MockConfigEntry(domain="sberhome", data={"audio_source_id": "sberhome-audio_test"})
    entry.add_to_hass(hass)
    coord = SimpleNamespace(
        staros_devices=[SimpleNamespace(serial_number="SN1", product="sberboom-r2", name="Boom")],
        enabled_device_uids=None,
    )
    manager = SpeakerAudioManager(hass, entry, coord)
    with pytest.raises(AudioError, match="audio_auth_required"):
        await manager.async_configure("SN1", True)
    assert not entry.options.get("audio_output")
    assert manager.status("SN1")["devices"][0]["auth_available"] is False
    await manager.async_close()


async def test_stop_during_preparation_prevents_late_start(audio_setup):
    from custom_components.sberhome.audio.manager import AudioError

    manager, _, _, _, codecs = audio_setup
    await manager.async_refresh_devices()
    await manager.async_configure("SN1", True)
    wait = asyncio.Event()
    manager.resolver = AsyncMock(side_effect=wait.wait)
    task = asyncio.create_task(manager.async_play("SN1", "https://example.test/a"))
    await asyncio.sleep(0)
    await manager.async_stop("SN1")
    with pytest.raises(AudioError):
        await task
    assert codecs == []
    assert manager.status("SN1")["devices"][0]["state"] == "idle"
    await manager.async_close()


async def test_codec_first_frame_is_ready_before_starting_receiver(audio_setup):
    manager, _, _, sessions, _ = audio_setup
    await manager.async_refresh_devices()
    await manager.async_configure("SN1", True)
    sessions.clear()
    entered, release = asyncio.Event(), asyncio.Event()

    class DelayedAudio:
        title = "Slow source"
        duration = None

        async def __aiter__(self):
            entered.set()
            await release.wait()
            yield b"x" * 160

        async def async_aclose(self):
            release.set()

    manager._codec_factory = lambda url: DelayedAudio()
    playing = asyncio.create_task(manager.async_play("SN1", "https://example.test/slow.mp3"))
    await entered.wait()
    try:
        # Only the silent preflight connection may exist while HTTP/decoder warms up.
        assert len(sessions) == 1
    finally:
        release.set()
        await playing
        await manager.async_close()
