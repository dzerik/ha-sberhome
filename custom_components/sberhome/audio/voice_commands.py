"""HA text synthesis and bounded recording delivery to the speaker assistant."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError, TemplateError
from homeassistant.helpers.template import Template
from salute_client.audio.stream import AudioSourceError
from salute_client.audio.voice import decode_voice_audio
from salute_mapper.gateway_entities import resolve_device_category

from ..const import DOMAIN
from ..tts_surrogate.service import SBER_SPEAKER_CATEGORY
from .manager import AudioError

if TYPE_CHECKING:
    from ..coordinator import SberHomeCoordinator


def tts_engines(hass: HomeAssistant) -> tuple[list[dict[str, Any]], str | None]:
    """List configured HA engines; recording input also works without TTS setup."""
    try:
        from homeassistant.components import tts
        from homeassistant.components.tts.const import DATA_TTS_MANAGER
        from homeassistant.components.tts.helper import get_engine_instance

        default = tts.async_default_engine(hass)
        ids = [state.entity_id for state in hass.states.async_all("tts")]
        # Match HA's engine list, including providers that have no entity platform.
        ids.extend(
            engine_id
            for engine_id, provider in hass.data[DATA_TTS_MANAGER].providers.items()
            if not provider.has_entity and engine_id not in ids
        )
        if default and default not in ids:
            ids.append(default)
        choices = []
        for entity_id in ids:
            engine = get_engine_instance(hass, entity_id)
            if engine is None:
                continue
            state = hass.states.get(entity_id)
            choices.append(
                {
                    "id": entity_id,
                    "name": state.name if state else (engine.name or entity_id),
                    "available": state is None or state.state != "unavailable",
                    "languages": list(engine.supported_languages),
                    "default_language": engine.default_language,
                }
            )
        return choices, default
    except (ImportError, KeyError):
        return [], None


async def async_synthesize(
    hass: HomeAssistant,
    message: str,
    *,
    engine: str | None,
    language: str | None,
    options: dict[str, Any] | None,
) -> bytes:
    """Use the configured HA engine, with no surrogate/native-speech fallback."""
    try:
        from homeassistant.components import tts

        source = tts.generate_media_source_id(
            hass, message, engine=engine, language=language, options=options, cache=False
        )
        _, audio = await tts.async_get_media_source_audio(hass, source)
    except Exception:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="voice_tts_unavailable"
        ) from None
    return audio


class VoiceCommandService:
    """Own pending synthesis/decode/send tasks so unloading cannot deliver late."""

    def __init__(self, coordinator: SberHomeCoordinator) -> None:
        self._coord = coordinator
        self._tasks: set[asyncio.Task[Any]] = set()
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None

    def _targets(self, device_ids: list[str], home_id: str | None) -> list[tuple[str, str]]:
        if self._closed:
            raise HomeAssistantError(translation_domain=DOMAIN, translation_key="voice_unavailable")
        if not isinstance(device_ids, list) or not 1 <= len(device_ids) <= 10:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="voice_invalid_target"
            )
        cache = self._coord.state_cache
        devices = cache.get_all_devices()
        targets = []
        selected = set()
        for uid in device_ids:
            if not isinstance(uid, str):
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="voice_invalid_target"
                )
            device = devices.get(uid)
            owner = cache.device_home_id(uid)
            if (
                device is None
                or not owner
                or (home_id is not None and owner != home_id)
                or resolve_device_category(device) != SBER_SPEAKER_CATEGORY
                or not isinstance(device.serial_number, str)
                or not device.serial_number
            ):
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="voice_invalid_target"
                )
            if uid not in selected:
                selected.add(uid)
                targets.append((uid, device.serial_number))
        if self._coord.audio is None or self._coord.audio.backend is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="audio_auth_required"
            )
        return targets

    async def _send(
        self, targets: list[tuple[str, str]], load: Callable[[], Awaitable[bytes]]
    ) -> dict[str, Any]:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        serials = list(dict.fromkeys(serial for _, serial in targets))
        audio = self._coord.audio
        assert audio is not None
        try:
            try:
                async with asyncio.timeout(90):
                    try:
                        await audio.async_validate_voice_targets(serials)
                    except AudioError as error:
                        raise ServiceValidationError(
                            translation_domain=DOMAIN, translation_key=error.code
                        ) from None
                    source = await load()
                    try:
                        pcm = await self._coord.hass.async_add_executor_job(
                            decode_voice_audio, source
                        )
                    except AudioSourceError:
                        raise ServiceValidationError(
                            translation_domain=DOMAIN, translation_key="voice_invalid_audio"
                        ) from None
            except TimeoutError:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="voice_timeout"
                ) from None
            if self._closed:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="voice_unavailable"
                )

            async def deliver(serial: str) -> dict[str, Any]:
                try:
                    async with asyncio.timeout(90):
                        result = await audio.async_send_voice(serial, pcm)
                except TimeoutError:
                    return {"ok": False, "error": "voice_timeout"}
                except AudioError as error:
                    return {"ok": False, "error": error.code}
                return {
                    "ok": True,
                    "status": result.status,
                    "samples_sent": result.samples_sent,
                    "packets_sent": result.packets_sent,
                }

            # Alias UUIDs share one physical delivery and each retain their own result.
            delivered = await asyncio.gather(*(deliver(serial) for serial in serials))
            by_serial = dict(zip(serials, delivered, strict=True))
            results = [{"device_id": uid, **by_serial[serial]} for uid, serial in targets]
            return {"ok": all(result["ok"] for result in results), "results": results}
        finally:
            self._tasks.discard(task)

    async def async_send_audio(
        self, device_ids: list[str], data: bytes, *, home_id: str | None = None
    ) -> dict[str, Any]:
        targets = self._targets(device_ids, home_id)

        async def load() -> bytes:
            return data

        return await self._send(targets, load)

    async def async_send_text(
        self,
        device_ids: list[str],
        message: str,
        *,
        home_id: str | None = None,
        tts_entity_id: str | None = None,
        language: str | None = None,
        tts_options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        targets = self._targets(device_ids, home_id)
        if not isinstance(message, str) or not message.strip() or len(message) > 4000:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="voice_invalid_message"
            )
        if "{{" in message or "{%" in message:
            try:
                message = str(Template(message, self._coord.hass).async_render(parse_result=False))
            except TemplateError:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="voice_invalid_message"
                ) from None
        if not message.strip() or len(message) > 1000:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="voice_invalid_message"
            )

        async def load() -> bytes:
            return await async_synthesize(
                self._coord.hass,
                message,
                engine=tts_entity_id,
                language=language,
                options=tts_options,
            )

        return await self._send(targets, load)

    async def async_close(self) -> None:
        if self._close_task is None:
            self._closed = True
            self._close_task = asyncio.create_task(self._close())
        cancelled = False
        while not self._close_task.done():
            try:
                await asyncio.shield(self._close_task)
            except asyncio.CancelledError:
                cancelled = True
        # Retrieve a possible cleanup failure before propagating caller cancellation.
        self._close_task.result()
        if cancelled:
            raise asyncio.CancelledError

    async def _close(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
