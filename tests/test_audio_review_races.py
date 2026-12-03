"""Owner regressions for replacement cancellation and live HA availability."""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.components.media_player import MediaPlayerState

from custom_components.sberhome.aiosber.exceptions import AuthError, NetworkError
from custom_components.sberhome.audio_entities import SberAudioPlayer
from tests.test_audio_runtime_extra import runtime_factory as runtime_factory


async def _event(event: asyncio.Event) -> None:
    """Fail a missing transition promptly instead of hanging the test runner."""
    await asyncio.wait_for(event.wait(), timeout=1)


async def _cancel_calls(*tasks: asyncio.Task) -> None:
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def test_cancelled_old_waiter_cannot_stop_its_started_replacement(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.hold = True
    resolving, cleaning, release_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def resolve_old() -> str:
        resolving.set()
        try:
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await release_cleanup.wait()
        return "https://example.test/old.mp3"

    old = asyncio.create_task(env.owner.async_play("SN1", "old media", resolve=resolve_old))
    replacement = None
    try:
        await _event(resolving)
        replacement = asyncio.create_task(
            env.owner.async_play("SN1", "https://example.test/replacement.mp3")
        )
        await _event(cleaning)
        # Replacement holds the serial lock while joining old cleanup. Its new
        # owner is installed before this cancelled waiter can reacquire the lock.
        old.cancel()
        await asyncio.sleep(0)
        release_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(old, timeout=1)
        await asyncio.wait_for(replacement, timeout=1)
        assert len(env.sources) == 1
        current = env.sources[0]
        assert current.url == "https://example.test/replacement.mp3"
        assert not current.closed.is_set()
        assert env.owner.states["SN1"].state == "playing"
        assert env.owner.states["SN1"].available
        await env.owner.async_stop("SN1")
        assert current.closed.is_set()
        assert env.sessions[-1].closed.is_set()
    finally:
        release_cleanup.set()
        await _cancel_calls(*(task for task in (old, replacement) if task is not None))


async def test_cancelled_replacement_waits_for_previous_cleanup_without_starting(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.hold = True
    await env.owner.async_play("SN1", "https://example.test/old.mp3")
    previous = env.sources[0]
    original_close = previous.async_aclose
    cleaning, release_cleanup, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    interrupted = []

    async def delayed_close() -> None:
        cleaning.set()
        try:
            await release_cleanup.wait()
            await original_close()
            finished.set()
        except asyncio.CancelledError:
            interrupted.append(True)
            raise

    previous.async_aclose = delayed_close
    replacement = asyncio.create_task(
        env.owner.async_play("SN1", "https://example.test/should-not-start.mp3")
    )
    try:
        await _event(cleaning)
        replacement.cancel()
        await asyncio.sleep(0)
        assert not replacement.done()
        assert not finished.is_set()
        assert not interrupted
        release_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(replacement, timeout=1)
        assert finished.is_set()
        assert previous.closed.is_set()
        assert len(env.sources) == 1
        assert all(session.closed.is_set() for session in env.sessions)
        assert env.owner.states["SN1"].state == "idle"
        assert not interrupted
    finally:
        release_cleanup.set()
        await _cancel_calls(replacement)


@pytest.mark.parametrize(
    "error", [AuthError("backend auth unavailable"), NetworkError("backend offline")]
)
async def test_backend_discovery_failure_keeps_playing_entity_available_for_stop(
    runtime_factory, error
):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.hold = True
    await env.owner.async_play("SN1", "https://example.test/current.mp3")
    player = SberAudioPlayer(env.owner, "SN1")
    source, session = env.sources[0], env.sessions[-1]
    assert player.available
    assert player.state == MediaPlayerState.PLAYING
    env.backend.async_devices.side_effect = error
    await env.owner.async_initialize()
    assert player.available
    assert player.state == MediaPlayerState.PLAYING
    assert env.owner.states["SN1"].error is None
    assert not source.closed.is_set()
    assert not session.closed.is_set()
    await player.async_media_stop()
    assert source.closed.is_set() and session.closed.is_set()
    assert player.state == MediaPlayerState.IDLE
    assert player.available


async def test_idle_lan_disconnect_and_new_ip_recovery_are_silent_and_keep_identity(
    runtime_factory,
):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    await env.owner.async_initialize()
    player = SberAudioPlayer(env.owner, "SN1")
    identity = player.unique_id
    assert player.available
    assert player.state == MediaPlayerState.IDLE
    assert not env.sources
    env.owner.resolver.side_effect = OSError("LAN peer is absent")
    await env.owner.async_initialize()
    assert not player.available
    assert env.owner.states["SN1"].error == "audio_unavailable"
    assert env.entry.options["audio_output"]["SN1"] is True
    env.owner.resolver.side_effect = None
    env.owner.resolver.return_value = "192.0.2.9"
    await env.owner.async_initialize()
    assert player.available
    assert player.state == MediaPlayerState.IDLE
    assert player.unique_id == identity
    assert env.owner.states["SN1"].error is None
    assert env.entry.options["audio_output"]["SN1"] is True
    assert env.sessions[-1].host == "192.0.2.9"
    assert all(session.closed.is_set() for session in env.sessions)
    assert not env.sources
