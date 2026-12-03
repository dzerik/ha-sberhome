"""Lifecycle regressions for overlapping HA shutdown, discovery and playback."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from custom_components.sberhome.audio_entities import SberAudioPlayer
from tests.test_audio_runtime_extra import runtime_factory as runtime_factory


async def _playing_with_delayed_cleanup(env):
    """Expose when the previous decoder enters and finishes resource cleanup."""
    env.hold = True
    await env.owner.async_play("SN1", "https://example.test/stream.mp3")
    source = env.sources[0]
    cleanup_started, allow_cleanup = asyncio.Event(), asyncio.Event()
    real_close = source.async_aclose

    async def close() -> None:
        cleanup_started.set()
        await allow_cleanup.wait()
        await real_close()

    source.async_aclose = close
    return source, cleanup_started, allow_cleanup


async def test_unload_joins_cleanup_already_started_by_stop(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    source, cleanup_started, allow_cleanup = await _playing_with_delayed_cleanup(env)
    env.backend.async_close = AsyncMock()
    stopping = asyncio.create_task(env.owner.async_stop("SN1"))
    await asyncio.wait_for(cleanup_started.wait(), timeout=1)
    unloading = asyncio.create_task(env.owner.async_close())
    try:
        done, _ = await asyncio.wait({unloading}, timeout=0.02)
        assert not done
        env.backend.async_close.assert_not_awaited()
    finally:
        allow_cleanup.set()
        await asyncio.wait_for(asyncio.gather(stopping, unloading), timeout=1)
    assert source.closed.is_set()
    env.backend.async_close.assert_awaited_once()


async def test_cancelling_first_unload_waiter_does_not_interrupt_shared_cleanup(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    source, cleanup_started, allow_cleanup = await _playing_with_delayed_cleanup(env)
    env.backend.async_close = AsyncMock()
    first = asyncio.create_task(env.owner.async_close())
    await asyncio.wait_for(cleanup_started.wait(), timeout=1)
    second = asyncio.create_task(env.owner.async_close())
    first.cancel()
    try:
        done, _ = await asyncio.wait({second}, timeout=0.02)
        assert not done
        env.backend.async_close.assert_not_awaited()
    finally:
        allow_cleanup.set()
        results = await asyncio.wait_for(
            asyncio.gather(first, second, return_exceptions=True), timeout=1
        )
    assert isinstance(results[0], asyncio.CancelledError)
    assert results[1] is None
    assert source.closed.is_set()
    env.backend.async_close.assert_awaited_once()


async def test_late_idle_probe_failure_preserves_playing_entity_stop(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    env.hold = True
    first_probe, release_probe = asyncio.Event(), asyncio.Event()

    async def resolve(_device):
        if not first_probe.is_set():
            first_probe.set()
            await release_probe.wait()
            raise OSError("old discovery timed out")
        return "192.0.2.9"

    env.owner.resolver = resolve
    probing = asyncio.create_task(env.owner.async_initialize())
    try:
        await asyncio.wait_for(first_probe.wait(), timeout=1)
        await env.owner.async_play("SN1", "https://example.test/new.mp3")
    finally:
        release_probe.set()
        await asyncio.wait_for(probing, timeout=1)
    player = SberAudioPlayer(env.owner, "SN1")
    assert player.available
    assert player.state == "playing"
    assert env.owner.states["SN1"].error is None
    await player.async_media_stop()
    assert env.sources[0].closed.is_set()
    assert player.state == "idle"
