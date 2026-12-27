"""Native speech behind the established TTS service, notify and panel interfaces.

The package/class names are retained for compatibility. No scenarios are
created, edited or run; legacy markers remain available for identification.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, TemplateError
from homeassistant.helpers.template import Template
from salute_mapper.gateway_entities import resolve_device_category

from ..const import DOMAIN, MESSAGE_TEMPLATE_ERROR, NO_SPEAKERS_IN_HOME

if TYPE_CHECKING:
    from ..coordinator import SberHomeCoordinator

SBER_SPEAKER_CATEGORY = "sber_speaker"


class TtsSurrogateService:
    """Native TTS behind the existing service/notify/panel compatibility API."""

    def __init__(self, coordinator: SberHomeCoordinator) -> None:
        self._coord = coordinator
        self._home_locks: dict[str, asyncio.Lock] = {}

    def _lock_for(self, home_id: str) -> asyncio.Lock:
        return self._home_locks.setdefault(home_id, asyncio.Lock())

    async def get_surrogate_id(self, home_id: str) -> None:
        """Compatibility for old panel clients: native speech needs no scenario."""
        if not self._all_speakers_in_home(home_id):
            raise self._no_speakers_error(home_id)
        return None

    async def send(self, home_id: str, message: str, device_ids: list[str] | None) -> None:
        """Render once, validate every target, send native text without scenario writes.

        An ACK confirms command acceptance, not completion of speech. Never
        replay or fall back to scenario execution after an ambiguous failure.
        """
        from ..audio.manager import AudioError

        message = self._render_template(message)
        if not isinstance(message, str) or not message.strip() or len(message) > 1000:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="speech_invalid_message"
            )
        targets = device_ids or self._all_speakers_in_home(home_id)
        if not targets:
            raise self._no_speakers_error(home_id)
        cache = self._coord.state_cache
        devices = cache.get_all_devices()
        serials: list[str] = []
        for uid in dict.fromkeys(targets):
            device = devices.get(uid)
            if (
                device is None
                or cache.device_home_id(uid) != home_id
                or resolve_device_category(device) != SBER_SPEAKER_CATEGORY
                or not isinstance(device.serial_number, str)
                or not device.serial_number
            ):
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="speech_invalid_target"
                )
            if device.serial_number not in serials:
                serials.append(device.serial_number)
        transport = self._coord.audio
        if transport is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="audio_auth_required"
            )
        async with self._lock_for(home_id):
            for serial in serials:
                try:
                    await transport.async_speak(serial, message)
                except AudioError as error:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key=error.code
                    ) from None

    def _render_template(self, message: str) -> str:
        """Keep the existing HA template semantics for direct callers."""
        if not isinstance(message, str) or ("{{" not in message and "{%" not in message):
            return message
        try:
            rendered = Template(message, self._coord.hass).async_render(parse_result=False)
        except TemplateError as err:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key=MESSAGE_TEMPLATE_ERROR,
                translation_placeholders={"error": str(err)},
            ) from err
        return str(rendered)

    def _all_speakers_in_home(self, home_id: str) -> list[str]:
        cache = self._coord.state_cache
        return [
            uid
            for uid, dto in cache.get_all_devices().items()
            if cache.device_home_id(uid) == home_id
            and resolve_device_category(dto) == SBER_SPEAKER_CATEGORY
        ]

    def _no_speakers_error(self, home_id: str) -> HomeAssistantError:
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=NO_SPEAKERS_IN_HOME,
            translation_placeholders={"home": self._home_name(home_id) or home_id},
        )

    def _home_name(self, home_id: str) -> str:
        for home in self._coord.state_cache.get_homes():
            if home.id == home_id:
                return home.name or ""
        return ""
