"""Standard HA entities for the SberHome local audio owner."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components import media_source
from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.components.media_player import (
    BrowseMedia,
    MediaPlayerDeviceClass,
    MediaPlayerEnqueue,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
)
from homeassistant.components.media_player.browse_media import async_process_play_media_url
from homeassistant.components.media_source.error import MediaSourceError
from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.entity import DeviceInfo, Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from ..const import DOMAIN
from .manager import AudioError, SpeakerAudioManager


def _raise_ha(error: AudioError) -> None:
    raise ServiceValidationError(translation_domain=DOMAIN, translation_key=error.code) from None


class SberAudioEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, owner: SpeakerAudioManager, serial: str, suffix: str) -> None:
        self.owner = owner
        self.serial = serial
        self._attr_unique_id = f"{serial}_{suffix}"
        self._attr_device_info: DeviceInfo = DeviceInfo(
            identifiers={(DOMAIN, serial)},
            name=owner.states[serial].name,
            manufacturer="Sber",
            model=owner.states[serial].product,
            serial_number=serial,
        )

    @property
    def device_info(self) -> DeviceInfo | None:
        """Link existing account devices without replacing their DTO metadata."""
        identifiers = {(DOMAIN, self.serial)}
        hass = getattr(self, "hass", None)
        if hass is None:
            return self._attr_device_info
        registry = dr.async_get(hass)
        scoped_lookup = getattr(registry, "async_get_device_by_identifier", None)
        if callable(scoped_lookup):
            entry_id = getattr(getattr(self.owner, "entry", None), "entry_id", None)
            if entry_id is None:
                return self._attr_device_info
            device = scoped_lookup((DOMAIN, self.serial), entry_id)
        else:
            # Older HA has only the legacy, unscoped lookup.
            legacy_lookup = getattr(registry, "async_get_device", None)
            device = legacy_lookup(identifiers=identifiers) if callable(legacy_lookup) else None
        if device is not None:
            return DeviceInfo(identifiers=identifiers)
        return self._attr_device_info

    @property
    def available(self) -> bool:
        return (
            self.serial in self.owner.states
            and self.owner.states[self.serial].enabled
            and self.owner.states[self.serial].available
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.owner.async_add_listener(self.async_write_ha_state))


class SberAudioPlayer(SberAudioEntity, MediaPlayerEntity):
    _attr_translation_key = "audio_output"
    _attr_device_class = MediaPlayerDeviceClass.SPEAKER
    _attr_supported_features = (
        MediaPlayerEntityFeature.PLAY_MEDIA
        | MediaPlayerEntityFeature.BROWSE_MEDIA
        | MediaPlayerEntityFeature.STOP
    )
    _attr_media_content_type = MediaType.MUSIC

    def __init__(self, owner: SpeakerAudioManager, serial: str) -> None:
        super().__init__(owner, serial, "audio_output")

    @property
    def state(self) -> MediaPlayerState:
        return MediaPlayerState(self.owner.states[self.serial].state)

    @property
    def media_title(self) -> str | None:
        return self.owner.states[self.serial].title

    @property
    def media_duration(self) -> int | None:
        duration = self.owner.states[self.serial].duration
        return int(duration) if duration is not None else None

    @property
    def media_position(self) -> int | None:
        return int(self.owner.states[self.serial].position)

    @property
    def media_position_updated_at(self) -> datetime | None:
        return self.owner.states[self.serial].position_updated_at

    async def async_play_media(
        self,
        media_type: str,
        media_id: str,
        enqueue: MediaPlayerEnqueue | None = None,
        announce: bool | None = None,
        **kwargs: Any,
    ) -> None:
        # Standard tts.speak supplies announce=True; beta replaces without resuming.
        if enqueue not in (None, MediaPlayerEnqueue.REPLACE):
            _raise_ha(AudioError("audio_invalid_source"))

        async def resolve() -> str:
            try:
                url = media_id
                if media_source.is_media_source_id(url):
                    item = await media_source.async_resolve_media(self.hass, url, self.entity_id)
                    url = item.url
                return async_process_play_media_url(self.hass, url)
            except (MediaSourceError, ValueError):
                raise AudioError("audio_invalid_source") from None

        try:
            await self.owner.async_play(self.serial, media_id, resolve=resolve)
        except AudioError as error:
            _raise_ha(error)

    async def async_media_stop(self) -> None:
        try:
            await self.owner.async_stop(self.serial)
        except AudioError as error:
            _raise_ha(error)

    async def async_browse_media(
        self,
        media_content_type: str | None = None,
        media_content_id: str | None = None,
    ) -> BrowseMedia:
        return await media_source.async_browse_media(
            self.hass,
            media_content_id,
            content_filter=lambda item: item.media_content_type.startswith("audio/"),
        )


class SberAudioEnabled(SberAudioEntity, SwitchEntity):
    _attr_translation_key = "audio_output_enabled"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_icon = "mdi:speaker-wireless"

    def __init__(self, owner: SpeakerAudioManager, serial: str) -> None:
        super().__init__(owner, serial, "audio_output_enabled")

    @property
    def available(self) -> bool:
        return self.serial in self.owner.states

    @property
    def is_on(self) -> bool:
        return self.owner.states[self.serial].enabled

    async def _set(self, enabled: bool) -> None:
        try:
            await self.owner.async_configure(self.serial, enabled)
        except AudioError as error:
            _raise_ha(error)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)


class SberAudioTest(SberAudioEntity, ButtonEntity):
    _attr_translation_key = "audio_test"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = ButtonDeviceClass.IDENTIFY

    def __init__(self, owner: SpeakerAudioManager, serial: str) -> None:
        super().__init__(owner, serial, "audio_test")

    async def async_press(self) -> None:
        try:
            await self.owner.async_test(self.serial)
        except AudioError as error:
            _raise_ha(error)


class SberAudioStatus(SberAudioEntity, SensorEntity):
    _attr_translation_key = "audio_status"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["disabled", "idle", "buffering", "playing", "error"]

    def __init__(self, owner: SpeakerAudioManager, serial: str) -> None:
        super().__init__(owner, serial, "audio_status")

    @property
    def available(self) -> bool:
        return self.serial in self.owner.states

    @property
    def native_value(self) -> str:
        state = self.owner.states[self.serial]
        if state.error:
            return "error"
        return state.state if state.enabled else "disabled"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"error_code": self.owner.states[self.serial].error}


@callback
def async_setup_audio_entities(
    entry: Any,
    platform: Platform,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Discover audio entities without reloading the account on every toggle."""
    owner = getattr(entry.runtime_data, "audio", None)
    if not isinstance(owner, SpeakerAudioManager):
        return
    entity_types = {
        Platform.MEDIA_PLAYER: SberAudioPlayer,
        Platform.SWITCH: SberAudioEnabled,
        Platform.BUTTON: SberAudioTest,
        Platform.SENSOR: SberAudioStatus,
    }
    entity_type = entity_types[platform]
    known: set[str] = set()

    @callback
    def discover() -> None:
        added = []
        for serial in owner.states:
            if serial in known:
                continue
            # The config switch is always discoverable. Keep every previously
            # configured entity even after disabling, preserving registry IDs.
            if platform is not Platform.SWITCH and serial not in entry.options.get(
                "audio_output", {}
            ):
                continue
            known.add(serial)
            added.append(entity_type(owner, serial))
        if added:
            async_add_entities(added)

    discover()
    entry.async_on_unload(owner.async_add_listener(discover))
