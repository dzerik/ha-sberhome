"""HA audio entities retain identity and use the native media source contract."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from homeassistant.components.media_player import BrowseMedia, MediaPlayerEnqueue, MediaPlayerState
from homeassistant.const import Platform
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.sberhome.audio_entities import (
    SberAudioEnabled,
    SberAudioPlayer,
    SberAudioStatus,
    SberAudioTest,
    async_setup_audio_entities,
)

from .test_audio_runtime_extra import SECRET
from .test_audio_runtime_extra import runtime_factory as runtime_factory


async def test_dynamic_discovery_keeps_player_and_registry_id_across_toggles(runtime_factory, hass):
    env = runtime_factory()
    env.entry.runtime_data = SimpleNamespace(audio=env.owner)
    added = {
        platform: []
        for platform in (Platform.MEDIA_PLAYER, Platform.SWITCH, Platform.BUTTON, Platform.SENSOR)
    }
    for platform, entities in added.items():
        async_setup_audio_entities(env.entry, platform, entities.extend)
    assert len(added[Platform.SWITCH]) == 1
    assert not added[Platform.MEDIA_PLAYER]
    await env.owner.async_configure("SN1", True)
    player = added[Platform.MEDIA_PLAYER][0]
    registered = er.async_get(hass).async_get_or_create(
        "media_player",
        "sberhome",
        player.unique_id,
        suggested_object_id="stable_audio",
        config_entry=env.entry,
    )
    assert env.owner.status("SN1")["devices"][0]["entity_id"] == registered.entity_id
    await env.owner.async_configure("SN1", False)
    assert not player.available
    await env.owner.async_configure("SN1", True)
    assert player.available
    assert len(added[Platform.MEDIA_PLAYER]) == 1 and added[Platform.MEDIA_PLAYER][0] is player
    assert all(len(entities) == 1 for entities in added.values())
    assert env.owner.status("SN1")["devices"][0]["entity_id"] == registered.entity_id
    assert player.device_info["identifiers"] == {("sberhome", "SN1")}


async def test_disabled_config_survives_restart_as_same_entities(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": False}})
    env.entry.runtime_data = SimpleNamespace(audio=env.owner)
    players = []
    async_setup_audio_entities(env.entry, Platform.MEDIA_PLAYER, players.extend)
    assert players[0].unique_id == "SN1_audio_output"
    assert not players[0].available
    assert SberAudioEnabled(env.owner, "SN1").available
    assert SberAudioStatus(env.owner, "SN1").native_value == "disabled"


async def test_late_backend_device_discovers_switch_without_reloading_account(runtime_factory):
    env = runtime_factory(known=[], devices=[])
    env.entry.runtime_data = SimpleNamespace(audio=env.owner)
    switches = []
    async_setup_audio_entities(env.entry, Platform.SWITCH, switches.extend)
    assert not switches
    env.backend.async_devices.return_value = [
        SimpleNamespace(serial="SN2", product="sberboom-r2", canonical_id="sberboom-r2_SN2")
    ]
    await env.owner.async_refresh_devices()
    assert len(switches) == 1 and switches[0].unique_id == "SN2_audio_output_enabled"
    await env.owner.async_refresh_devices()
    assert len(switches) == 1


def test_platform_setup_without_audio_owner_is_noop():
    added = []
    for data in (None, SimpleNamespace(audio=None), SimpleNamespace(audio=object())):
        async_setup_audio_entities(
            SimpleNamespace(runtime_data=data), Platform.MEDIA_PLAYER, added.extend
        )
    assert added == []


async def test_player_metadata_and_diagnostics_follow_live_owner(runtime_factory):
    env = runtime_factory(options={"audio_output": {"SN1": True}})
    player = SberAudioPlayer(env.owner, "SN1")
    sensor = SberAudioStatus(env.owner, "SN1")
    switch = SberAudioEnabled(env.owner, "SN1")
    state = env.owner.states["SN1"]
    state.state = "buffering"
    assert player.state == MediaPlayerState.BUFFERING
    state.title, state.duration, state.position = "Track title", 123.0, 7.0
    state.position_updated_at = datetime.now(UTC)
    assert player.media_title == "Track title" and player.media_duration == 123.0
    assert player.media_position == 7.0
    assert player.media_position_updated_at == state.position_updated_at
    assert sensor.available and switch.available and switch.is_on
    state.error = "audio_certificate_mismatch"
    assert sensor.native_value == "error"
    assert sensor.extra_state_attributes == {"error_code": "audio_certificate_mismatch"}
    state.error, state.enabled = None, False
    assert sensor.native_value == "disabled" and not switch.is_on


async def test_native_browse_passes_audio_filter_and_requested_folder(
    runtime_factory, hass, monkeypatch
):
    env = runtime_factory()
    player = SberAudioPlayer(env.owner, "SN1")
    player.hass = hass
    audio = BrowseMedia(
        title="Audio",
        media_class="music",
        media_content_id="media-source://media_source/song.mp3",
        media_content_type="audio/mpeg",
        can_play=True,
        can_expand=False,
    )
    video = BrowseMedia(
        title="Video",
        media_class="video",
        media_content_id="media-source://media_source/video.mp4",
        media_content_type="video/mp4",
        can_play=True,
        can_expand=False,
    )

    async def browse(hass_arg, folder, *, content_filter):
        assert hass_arg is hass and folder == "media-source://media_source/library"
        return [item for item in (audio, video) if content_filter(item)]

    monkeypatch.setattr(
        "custom_components.sberhome.audio_entities.media_source.async_browse_media", browse
    )
    assert await player.async_browse_media(
        media_content_id="media-source://media_source/library"
    ) == [audio]


@pytest.mark.parametrize("action", ["enable", "test", "play", "stop"])
async def test_actions_translate_real_owner_errors_without_secret(
    runtime_factory, hass, monkeypatch, action, caplog
):
    env = runtime_factory()
    if action == "enable":
        env.backend.async_devices.side_effect = RuntimeError(SECRET)
        execute = SberAudioEnabled(env.owner, "SN1").async_turn_on
        expected = "audio_unavailable"
    elif action == "test":
        execute = SberAudioTest(env.owner, "SN1").async_press
        expected = "audio_disabled"
    else:
        player = SberAudioPlayer(env.owner, "SN1")
        player.hass = hass
        if action == "play":
            monkeypatch.setattr(
                "custom_components.sberhome.audio_entities.async_process_play_media_url",
                lambda hass, url: url,
            )

            def execute():
                return player.async_play_media(
                    "music",
                    "https://example.test/track",
                    enqueue=MediaPlayerEnqueue.REPLACE,
                    announce=True,
                )

            expected = "audio_disabled"
        else:
            await env.owner.async_close()
            execute = player.async_media_stop
            expected = "audio_unavailable"
    with pytest.raises(ServiceValidationError) as raised:
        await execute()
    assert raised.value.translation_key == expected
    assert raised.value.translation_domain == "sberhome"
    assert SECRET not in str(raised.value) + repr(env.owner.status()) + caplog.text


async def test_invalid_media_source_is_safe_translated_error(
    runtime_factory, hass, monkeypatch, caplog
):
    from homeassistant.components.media_source import Unresolvable

    env = runtime_factory(options={"audio_output": {"SN1": True}})
    player = SberAudioPlayer(env.owner, "SN1")
    player.hass = hass
    player.entity_id = "media_player.audio"
    monkeypatch.setattr(
        "custom_components.sberhome.audio_entities.media_source.async_resolve_media",
        AsyncMock(side_effect=Unresolvable(SECRET)),
    )
    with pytest.raises(ServiceValidationError) as raised:
        await player.async_play_media("music", "media-source://tts/unavailable")
    assert raised.value.translation_key == "audio_invalid_source"
    assert SECRET not in str(raised.value) + caplog.text


async def test_entity_subscription_writes_status_and_is_removed_with_entity(runtime_factory, hass):
    env = runtime_factory()
    switch = SberAudioEnabled(env.owner, "SN1")
    from homeassistant.helpers.entity_component import EntityComponent

    component = EntityComponent(logging.getLogger(__name__), "switch", hass)
    await component.async_add_entities([switch])
    await switch.async_turn_on()
    assert hass.states.get(switch.entity_id).state == "on"
    await switch.async_turn_off()
    assert hass.states.get(switch.entity_id).state == "off"
    await switch.async_remove()
    removed_state = hass.states.get(switch.entity_id)
    await env.owner.async_configure("SN1", True)
    assert hass.states.get(switch.entity_id) is removed_state
    assert removed_state.state == "unavailable"
