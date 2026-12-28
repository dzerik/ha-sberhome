"""Standard HA media actions share one local audio owner."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.media_player import MediaPlayerEntityFeature, MediaPlayerState
from homeassistant.const import EntityCategory
from homeassistant.exceptions import ServiceValidationError


def manager():
    state = SimpleNamespace(
        available=True,
        enabled=True,
        state="playing",
        error=None,
        title="Song",
        duration=60.0,
        position=3.0,
        name="Boom",
        product="sberboom-r2",
        position_updated_at=None,
    )
    return SimpleNamespace(
        states={"SN1": state},
        async_play=AsyncMock(),
        async_stop=AsyncMock(),
        async_configure=AsyncMock(),
        async_test=AsyncMock(),
        async_add_listener=MagicMock(return_value=lambda: None),
    )


async def test_player_accepts_standard_tts_announce(hass):
    from custom_components.sberhome.audio.entities import SberAudioPlayer

    owner = manager()
    player = SberAudioPlayer(owner, "SN1")
    player.hass = hass
    player.entity_id = "media_player.boom_audio"
    with (
        patch(
            "custom_components.sberhome.audio.entities.media_source.is_media_source_id",
            return_value=True,
        ),
        patch(
            "custom_components.sberhome.audio.entities.media_source.async_resolve_media",
            AsyncMock(return_value=SimpleNamespace(url="https://ha.test/tts.mp3")),
        ),
        patch(
            "custom_components.sberhome.audio.entities.async_process_play_media_url",
            return_value="https://ha.test/tts.mp3",
        ),
    ):
        await player.async_play_media("music", "media-source://tts/test", announce=True)
        assert await owner.async_play.await_args.kwargs["resolve"]() == "https://ha.test/tts.mp3"
    assert owner.async_play.await_args.args == ("SN1", "media-source://tts/test")
    assert player.supported_features & MediaPlayerEntityFeature.PLAY_MEDIA
    assert not player.supported_features & MediaPlayerEntityFeature.MEDIA_ANNOUNCE
    assert player.state == MediaPlayerState.PLAYING
    assert player.media_title == "Song" and player.media_position == 3.0
    assert player.unique_id == "SN1_audio_output"


async def test_player_rejects_queue_and_maps_safe_error(hass):
    from custom_components.sberhome.audio.entities import SberAudioPlayer
    from custom_components.sberhome.audio.manager import AudioError

    owner = manager()
    player = SberAudioPlayer(owner, "SN1")
    player.hass = hass
    with pytest.raises(ServiceValidationError):
        await player.async_play_media("music", "https://ha.test/a", enqueue="add")
    owner.async_stop.side_effect = AudioError("audio_disabled")
    with pytest.raises(ServiceValidationError) as err:
        await player.async_media_stop()
    assert err.value.translation_key == "audio_disabled"


async def test_config_entities_use_same_owner_and_stable_device():
    from custom_components.sberhome.audio.entities import (
        SberAudioEnabled,
        SberAudioStatus,
        SberAudioTest,
    )

    owner = manager()
    switch = SberAudioEnabled(owner, "SN1")
    assert switch.entity_category == EntityCategory.CONFIG
    assert switch.is_on and switch.available
    await switch.async_turn_on()
    await switch.async_turn_off()
    assert owner.async_configure.await_args_list[0].args == ("SN1", True)
    button = SberAudioTest(owner, "SN1")
    await button.async_press()
    owner.async_test.assert_awaited_once_with("SN1")
    assert switch.device_info["identifiers"] == {("sberhome", "SN1")}
    sensor = SberAudioStatus(owner, "SN1")
    assert sensor.native_value == "playing"
    assert sensor.entity_registry_enabled_default is False
    owner.states["SN1"].error = "audio_unavailable"
    assert sensor.native_value == "error"
