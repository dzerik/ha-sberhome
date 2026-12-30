"""HA ownership, identity and lifecycle for an opt-in local audio output."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlsplit
from uuid import uuid4

from homeassistant.core import HomeAssistant, callback
from salute_client.cast import CastCertificateError, CastProtocolError
from salute_client.exceptions import AuthError
from salute_client.sboom import StarOSDevice, StarOSIdentityError, StarOSResolver
from websockets.exceptions import WebSocketException

from .discovery import async_discover_speaker

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry
    from salute_client.cast.transport import WebSocketFactory
    from salute_client.cast.voice import VoiceCommandResult

    from ..coordinator import SberHomeCoordinator

CONF_AUDIO_OUTPUT = "audio_output"
CONF_AUDIO_SOURCE_ID = "audio_source_id"
_LOGGER = logging.getLogger(__name__)


class AudioError(Exception):
    """An audio error with a safe, translatable code, never a remote URL/token."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class AudioSource(Protocol):
    title: str | None
    duration: float | None

    def __aiter__(self) -> AsyncIterator[bytes]: ...
    async def async_aclose(self) -> None: ...


class AudioSession(Protocol):
    async def async_speak(self, message: str) -> None: ...
    async def async_send_voice(self, pcm: bytes) -> VoiceCommandResult: ...
    async def async_probe(self) -> None: ...
    async def async_play(
        self, frames: AsyncIterator[bytes], *, on_progress: Callable[[int], None] | None = None
    ) -> None: ...
    async def async_close(self) -> None: ...


class AudioBackend(Protocol):
    async def async_devices(self) -> list[Any]: ...


@dataclass(slots=True)
class AudioDeviceState:
    serial: str
    product: str
    name: str
    enabled: bool = False
    available: bool = False
    state: str = "idle"
    error: str | None = None
    title: str | None = None
    duration: float | None = None
    position: float = 0.0
    position_updated_at: datetime | None = None


async def async_resolve_speaker(
    hass: HomeAssistant,
    device: Any,
    *,
    resolver: StarOSResolver | None = None,
    probe: Callable[[str], Awaitable[bool]] | None = None,
) -> str:
    """Combine the local control channel and shared DNS-SD for one physical speaker."""
    from .voice_coexistence import speaker_candidates

    active, configured = speaker_candidates(hass, device.serial, device.product)

    candidates: tuple[StarOSDevice, ...] = ()
    attempted: set[str] = set()

    async def discover() -> StarOSDevice | None:
        nonlocal candidates
        candidates = await async_discover_speaker(hass, device.canonical_id)
        return candidates[0] if candidates else None

    async def verify(host: str) -> bool:
        if probe is None or host in attempted:
            return False
        attempted.add(host)
        return await probe(host)

    try:
        host = await (resolver or StarOSResolver()).resolve(
            device.serial,
            device.product,
            active=active,
            configured=configured,
            probe=verify,
            discover=discover,
        )
    except StarOSIdentityError:
        raise AudioError("audio_certificate_mismatch") from None
    if host is None:
        raise AudioError("audio_unavailable")
    if len(candidates) > 1 and probe is not None:
        # The resolver checked the identity, model and port of this single
        # service record. Only addresses vary. Probe before the first send.
        for candidate in candidates:
            if await verify(candidate.host):
                return candidate.host
        raise AudioError("audio_unavailable")
    return host


class SpeakerAudioManager:
    """One instance per config entry; one owned transmission per speaker."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        coordinator: SberHomeCoordinator,
        *,
        backend: AudioBackend | None = None,
        source_id: str | None = None,
        http: Any = None,
        resolver: Any = None,
        session_factory: Callable[..., AudioSession] | None = None,
        codec_factory: Callable[[str], AudioSource] | None = None,
        codec_probe: Callable[[], bool] | None = None,
    ) -> None:
        self.hass = hass
        self.entry = entry
        self.coordinator = coordinator
        self.backend = backend
        self._source_id = (
            source_id or entry.data.get(CONF_AUDIO_SOURCE_ID) or f"sberhome-audio_{uuid4()}"
        )
        self.http = http
        self.resolver = resolver
        self._addresses = StarOSResolver()
        self._session_factory = session_factory
        self._codec_factory = codec_factory
        self._codec_probe = codec_probe
        self._states: dict[str, AudioDeviceState] = {}
        self._devices: dict[str, Any] = {}
        self._listeners: set[Callable[[], None]] = set()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._speech_tasks: set[asyncio.Task[Any]] = set()
        self._speech_locks: dict[str, asyncio.Lock] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._clock: Any = None
        self._closed = False
        self._close_task: asyncio.Task[None] | None = None
        self._refresh_task: asyncio.Task[None] | None = None
        self._last_check = float("-inf")
        self._sync_known()

    @property
    def states(self) -> dict[str, AudioDeviceState]:
        self._sync_known()
        return self._states

    @property
    def source_id(self) -> str:
        return str(self._source_id)

    def _options(self) -> dict[str, bool]:
        raw = self.entry.options.get(CONF_AUDIO_OUTPUT, {})
        return (
            {key: value for key, value in raw.items() if isinstance(value, bool)}
            if isinstance(raw, dict)
            else {}
        )

    def _selected(self, serial: str) -> bool:
        selected = self.coordinator.enabled_device_uids
        return selected is None or serial in selected

    def _virtual(self, serial: str, product: str) -> bool:
        """A cloud pair has no audio socket, including via backend discovery."""
        if product == "stereopair":
            return True
        return any(
            serial in (uid, self.coordinator.devices[uid].serial_number)
            for uid in getattr(self.coordinator, "stereo_pairs", {})
        )

    def _remember(self, serial: str, product: str, name: str) -> None:
        if self._virtual(serial, product) or not self._selected(serial):
            return
        if serial not in self._states:
            self._states[serial] = AudioDeviceState(
                serial, product, name, enabled=self._options().get(serial, False)
            )

    def _sync_known(self) -> None:
        for device in self.coordinator.staros_devices:
            if device.serial_number and device.product:
                self._remember(
                    device.serial_number, device.product, device.name or device.serial_number
                )

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> Callable[[], None]:
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    @callback
    def _notify(self) -> None:
        for listener in tuple(self._listeners):
            listener()

    def status(self, serial: str | None = None) -> dict[str, Any]:
        self._sync_known()
        return {
            "devices": [
                {
                    "serial": s.serial,
                    "enabled": s.enabled,
                    "available": s.available,
                    "state": s.state,
                    "error": s.error,
                    "error_message": None,
                    "entity_id": self._entity_id(s.serial),
                    "model_supported": True,
                    "auth_available": self.backend is not None,
                }
                for s in self._states.values()
                if serial is None or s.serial == serial
            ]
        }

    def _entity_id(self, serial: str) -> str | None:
        from homeassistant.helpers import entity_registry as er

        return er.async_get(self.hass).async_get_entity_id(
            "media_player", "sberhome", f"{serial}_audio_output"
        )

    def _state(self, serial: str) -> AudioDeviceState:
        self._sync_known()
        if self._closed or serial not in self._states or not self._selected(serial):
            raise AudioError("audio_unavailable")
        return self._states[serial]

    async def async_refresh_devices(self) -> None:
        self._sync_known()
        if self.backend is not None and not self._closed:
            try:
                devices = await self.backend.async_devices()
                for device in devices:
                    if self._virtual(device.serial, device.product):
                        continue
                    self._devices[device.serial] = device
                    self._remember(device.serial, device.product, device.serial)
            except Exception as error:
                # Backend discovery cannot take Stop away from an active owner.
                code = (
                    "audio_auth_required" if isinstance(error, AuthError) else "audio_unavailable"
                )
                for serial, state in self._states.items():
                    if state.enabled and serial not in self._tasks:
                        state.error, state.available = code, False
        self._notify()

    async def async_initialize(self) -> None:
        await self.async_refresh_devices()
        for serial, state in tuple(self._states.items()):
            if state.enabled and serial not in self._tasks:
                try:
                    await self._prepare(serial)
                except AudioError as error:
                    if state.enabled and not self._closed and serial not in self._tasks:
                        state.error, state.available = error.code, False
                else:
                    if state.enabled and not self._closed and serial not in self._tasks:
                        state.available = True
                        if state.error != "audio_playback_failed":
                            state.error = None
        self._notify()

    @callback
    def async_handle_coordinator_update(self) -> None:
        self._sync_known()
        self._notify()
        if (
            not self._closed
            and (self._refresh_task is None or self._refresh_task.done())
            and monotonic() - self._last_check >= 30
            and (not self._devices or any(s.enabled for s in self._states.values()))
        ):
            self._last_check = monotonic()
            self._refresh_task = self.hass.async_create_background_task(
                self.async_initialize(), "sberhome audio discovery"
            )

    def _new_session(
        self, host: str, device: Any, *, ws_factory: WebSocketFactory | None = None
    ) -> AudioSession:
        options: dict[str, Any] = {"ws_factory": ws_factory} if ws_factory is not None else {}
        if self._session_factory:
            return self._session_factory(host, device, self.source_id, **options)
        from salute_client.cast import SberCastSession, StarPtpClock

        if self._clock is None:
            self._clock = StarPtpClock()
        return SberCastSession(host, device, self.source_id, clock=self._clock, **options)

    def _new_source(self, source: str) -> AudioSource:
        if self._codec_factory:
            return self._codec_factory(source)
        from salute_client.audio import AudioStream

        return AudioStream(source, http=self.http)

    async def _check_codec(self) -> None:
        if self._codec_probe:
            available = await self.hass.async_add_executor_job(self._codec_probe)
        else:
            from salute_client.audio import async_codec_available

            available = await async_codec_available()
        if not available:
            raise AudioError("audio_codec_unavailable")

    async def _device(self, serial: str) -> Any:
        if self.backend is None:
            raise AudioError("audio_auth_required")
        devices = await self.backend.async_devices()
        device = next((d for d in devices if d.serial == serial), None)
        if device is None or self._virtual(serial, device.product):
            raise AudioError("audio_unavailable")
        self._devices[serial] = device
        return device

    async def _probe(self, host: str, device: Any) -> None:
        from .voice_coexistence import async_check_probe_allowed

        await async_check_probe_allowed(self.hass, host, device.serial, device.product)
        session = self._new_session(host, device)
        try:
            await session.async_probe()
        finally:
            await session.async_close()

    async def _resolve(self, device: Any, *, check: bool = False) -> str:
        """Only retry discovery before any speech or media has been sent."""
        # Speech and voice preflight already hold the lock. A background
        # readiness check must not keep it while waiting for discovery.
        guard = (
            self._speech_locks.setdefault(device.serial, asyncio.Lock())
            if check
            else contextlib.nullcontext()
        )
        verified = None
        rejected: set[str] = set()

        async def probe(host: str) -> bool:
            nonlocal verified
            try:
                async with guard, asyncio.timeout(2):
                    await self._probe(host, device)
            except CastCertificateError:
                rejected.add(host)
                return False
            except (OSError, CastProtocolError, WebSocketException):
                return False
            verified = host
            return True

        if self.resolver is not None:
            host: str = await self.resolver(device)
        else:
            try:
                host = await async_resolve_speaker(
                    self.hass, device, resolver=self._addresses, probe=probe
                )
            except AudioError as error:
                if rejected and error.code == "audio_unavailable":
                    raise CastCertificateError("Saved peer certificate changed") from None
                raise
            if host in rejected:
                raise CastCertificateError("Discovered peer certificate changed")
        if check and verified != host:
            async with guard:
                await self._probe(host, device)
            self._addresses.remember(device.serial, device.product, host)
        return host

    async def _prepare(self, serial: str) -> tuple[Any, str]:
        self._state(serial)
        try:
            device = await self._device(serial)
            await self._check_codec()
            host = await self._resolve(device, check=True)
        except AudioError:
            raise
        except CastCertificateError:
            invalidate = getattr(self.backend, "invalidate", None)
            if callable(invalidate):
                invalidate()
            raise AudioError("audio_certificate_mismatch") from None
        except AuthError:
            invalidate = getattr(self.backend, "invalidate", None)
            if callable(invalidate):
                invalidate()
            raise AudioError("audio_auth_required") from None
        except Exception:
            raise AudioError("audio_unavailable") from None
        self._state(serial)
        return device, host

    async def async_configure(self, serial: str, enabled: bool) -> None:
        state = self._state(serial)
        lock = self._locks.setdefault(serial, asyncio.Lock())
        async with lock:
            self._state(serial)
            if enabled:
                if CONF_AUDIO_SOURCE_ID not in self.entry.data:
                    self.hass.config_entries.async_update_entry(
                        self.entry, data={**self.entry.data, CONF_AUDIO_SOURCE_ID: self.source_id}
                    )
                try:
                    await self._prepare(serial)
                    state.available, state.error = True, None
                except AudioError as error:
                    state.error = error.code
                    self._notify()
                    raise
            else:
                state.enabled = False
                await self._stop_locked(serial)
                state.available = False
            self._state(serial)
            state.enabled = enabled
            options = {**self._options(), serial: enabled}
            self.hass.config_entries.async_update_entry(
                self.entry, options={**self.entry.options, CONF_AUDIO_OUTPUT: options}
            )
            self._notify()

    async def async_apply_options(self) -> None:
        for serial, state in self._states.items():
            enabled = self._options().get(serial, False)
            if state.enabled and not enabled:
                state.enabled = False
                await self.async_stop(serial)
                state.available = False
            state.enabled = enabled
        self.async_handle_coordinator_update()

    @staticmethod
    def validate_source(source: str) -> None:
        try:
            parsed = urlsplit(source)
            valid = (
                parsed.scheme in {"http", "https"}
                and bool(parsed.hostname)
                and not parsed.username
                and not parsed.password
            )
        except ValueError:
            valid = False
        if not valid:
            raise AudioError("audio_invalid_source")

    async def async_play(
        self,
        serial: str,
        source: str,
        *,
        test: bool = False,
        resolve: Callable[[], Awaitable[str]] | None = None,
    ) -> None:
        if not test and resolve is None:
            self.validate_source(source)
        state = self._state(serial)
        lock = self._locks.setdefault(serial, asyncio.Lock())
        async with lock:
            self._state(serial)
            if not state.enabled:
                raise AudioError("audio_disabled")
            await self._stop_locked(serial)
            self._state(serial)
            state.state, state.error, state.position = "buffering", None, 0.0
            started: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            task = self.hass.async_create_background_task(
                self._run(serial, source, started, test=test, resolve=resolve),
                f"sberhome audio {serial}",
                # Register the task and notify buffering before even a ready probe can play.
                eager_start=False,
            )

            def completed(done: asyncio.Task[None]) -> None:
                if self._tasks.get(serial) is done:
                    self._tasks.pop(serial)
                if not started.done():
                    started.set_exception(AudioError("audio_playback_failed"))

            task.add_done_callback(completed)
            self._tasks[serial] = task
            self._notify()
        try:
            # This invocation owns readiness as well as the transmission. Cancel
            # readiness on timeout/caller cancellation before joining _run, so
            # its cleanup cannot publish an error to an abandoned shielded future.
            await asyncio.wait_for(started, timeout=30)
        except (TimeoutError, asyncio.CancelledError) as error:
            async with lock:
                if self._tasks.get(serial) is task:
                    await self._stop_locked(serial)
                    self._notify()
            if isinstance(error, asyncio.CancelledError):
                raise
            raise AudioError("audio_playback_failed") from None

    async def _run(
        self,
        serial: str,
        source: str,
        started: asyncio.Future[None],
        *,
        test: bool,
        resolve: Callable[[], Awaitable[str]] | None = None,
    ) -> None:
        state = self._states[serial]
        stream: AudioSource | None = None
        session: AudioSession | None = None
        try:
            if resolve is not None:
                source = await resolve()
                self.validate_source(source)
            device, host = await self._prepare(serial)
            state.available, state.error = True, None
            if test:
                from salute_client.audio import AudioStream

                stream = AudioStream.test_tone()
            else:
                stream = self._new_source(source)
            iterator = stream.__aiter__()
            # Decode/download a first bounded packet before scheduling the
            # receiver's monotonic start. Slow HTTP/TTS must not consume its
            # entire startup window while the speaker is already running.
            first = await anext(iterator)

            async def ready_frames() -> AsyncIterator[bytes]:
                try:
                    yield first
                    async for packet in iterator:
                        yield packet
                finally:
                    close = getattr(iterator, "aclose", None)
                    if callable(close):
                        await close()

            # The first frame may have taken seconds to arrive. A lease can
            # start after the readiness probe and before this direct stream.
            from .voice_coexistence import async_check_probe_allowed

            await async_check_probe_allowed(self.hass, host, serial, device.product)
            session = self._new_session(host, device)

            def progress(frames: int) -> None:
                state.state, state.position = "playing", frames * 0.02
                state.position_updated_at = datetime.now(UTC)
                state.title, state.duration = stream.title, stream.duration
                if not started.done():
                    started.set_result(None)
                if frames == 1 or frames % 50 == 0:
                    self._notify()

            await session.async_play(ready_frames(), on_progress=progress)
            if not started.done():
                raise AudioError("audio_playback_failed")
        except asyncio.CancelledError:
            if not started.done():
                started.set_exception(AudioError("audio_playback_failed"))
            raise
        except Exception as error:
            if isinstance(error, CastProtocolError):
                _LOGGER.warning(
                    "Local audio transport failed: kind=%s "
                    "received_close=%s sent_close=%s errno=%s "
                    "clock_age_us=%s clock_samples=%s clock_width_us=%s clock_seq=%s",
                    error.diagnostic_code,
                    getattr(error, "ws_close_code", None),
                    getattr(error, "ws_sent_close_code", None),
                    getattr(error, "errno", None),
                    getattr(error, "age_us", None),
                    getattr(error, "sample_count", None),
                    getattr(error, "intersection_width_us", None),
                    getattr(error, "sequence", None),
                )
            code = error.code if isinstance(error, AudioError) else "audio_playback_failed"
            state.error = code
            if not started.done():
                started.set_exception(AudioError(code))
        finally:
            if session:
                with contextlib.suppress(Exception):
                    await session.async_close()
            if stream:
                with contextlib.suppress(Exception):
                    await stream.async_aclose()
            state.state = "idle"
            if state.error in {
                "audio_unavailable",
                "audio_auth_required",
                "audio_certificate_mismatch",
                "audio_codec_unavailable",
            }:
                state.available = False
            self._notify()

    async def async_speak(self, serial: str, message: str) -> None:
        """Native speech for an owned speaker; independent of stream opt-in/codec."""
        from salute_client.cast.errors import CastProtocolError
        from salute_client.cast.wire import speech_payload

        try:
            speech_payload(message)
        except CastProtocolError:
            raise AudioError("speech_invalid_message") from None
        await self._async_speech(serial, lambda session: session.async_speak(message))

    async def async_send_voice(self, serial: str, pcm: bytes) -> VoiceCommandResult:
        """Send assistant input, sharing native speech's per-speaker ownership."""
        from salute_client.cast.voice import validate_pcm

        try:
            validate_pcm(pcm)
        except ValueError:
            raise AudioError("voice_invalid_audio") from None
        if serial in self._tasks:
            raise AudioError("voice_busy")
        return await self._async_speech(
            serial,
            lambda session: session.async_send_voice(pcm),
            error_code="voice_unavailable",
            borrow_transport=True,
        )

    async def async_validate_voice_targets(self, serials: list[str]) -> None:
        """Check local coexistence before sending text to a synthesis provider."""
        from .voice_coexistence import async_validate_voice_transport

        for serial in dict.fromkeys(serials):
            if self._closed:
                raise AudioError("voice_unavailable")
            if serial in self._tasks:
                raise AudioError("voice_busy")
            try:
                device = await self._device(serial)
                async with self._speech_locks.setdefault(serial, asyncio.Lock()):
                    host = await self._resolve(device)
                await async_validate_voice_transport(
                    self.hass, host, serial, product=device.product
                )
            except AudioError:
                raise
            except CastCertificateError:
                raise AudioError("audio_certificate_mismatch") from None
            except AuthError:
                raise AudioError("audio_auth_required") from None
            except Exception:
                raise AudioError("voice_unavailable") from None

    async def _async_speech[T](
        self,
        serial: str,
        operation: Callable[[AudioSession], Awaitable[T]],
        *,
        error_code: str = "speech_unavailable",
        borrow_transport: bool = False,
    ) -> T:
        if self._closed:
            raise AudioError(error_code)
        task = asyncio.current_task()
        assert task is not None
        self._speech_tasks.add(task)
        try:
            async with self._speech_locks.setdefault(serial, asyncio.Lock()):
                if self._closed:
                    raise AudioError(error_code)
                device = await self._device(serial)
                host = await self._resolve(device)
                if self._closed:
                    raise AudioError(error_code)
                from .voice_coexistence import async_speech_transport

                if borrow_transport and serial in self._tasks:
                    raise AudioError("voice_busy")
                async with async_speech_transport(
                    self.hass,
                    host,
                    serial,
                    product=device.product,
                    borrow_transport=borrow_transport,
                ) as ws_factory:
                    if self._closed:
                        raise AudioError(error_code)
                    session = self._new_session(host, device, ws_factory=ws_factory)
                    try:
                        result = await operation(session)
                        self._addresses.remember(serial, device.product, host)
                        return result
                    finally:
                        await session.async_close()
        except AudioError:
            raise
        except CastCertificateError:
            invalidate = getattr(self.backend, "invalidate", None)
            if callable(invalidate):
                invalidate()
            raise AudioError("audio_certificate_mismatch") from None
        except AuthError:
            invalidate = getattr(self.backend, "invalidate", None)
            if callable(invalidate):
                invalidate()
            raise AudioError("audio_auth_required") from None
        except Exception as error:
            trace = error.__traceback__
            while trace is not None and trace.tb_next is not None:
                trace = trace.tb_next
            site = f"{trace.tb_frame.f_code.co_name}:{trace.tb_lineno}" if trace else "unknown"
            # Never log exception text, URLs, audio content or authentication.
            _LOGGER.warning(
                "Local speech delivery failed: kind=%s site=%s diagnostic=%s "
                "received_close=%s sent_close=%s errno=%s",
                type(error).__name__,
                site,
                getattr(error, "diagnostic_code", None),
                getattr(error, "ws_close_code", None),
                getattr(error, "ws_sent_close_code", None),
                getattr(error, "errno", None),
            )
            raise AudioError(error_code) from None
        finally:
            self._speech_tasks.discard(task)

    async def async_test(self, serial: str) -> None:
        await self.async_play(serial, "", test=True)

    async def _stop_locked(self, serial: str) -> None:
        task = self._tasks.pop(serial, None)
        if task:
            task.cancel()
            cleanup = asyncio.gather(task, return_exceptions=True)
            try:
                await asyncio.shield(cleanup)
            except asyncio.CancelledError:
                await cleanup
                raise
        self._states[serial].state = "idle"

    async def async_stop(self, serial: str) -> None:
        # Stopping an already owned transmission remains safe after deselection;
        # selection gates only authorize new playback, never prevent cleanup.
        if self._closed or serial not in self._states:
            raise AudioError("audio_unavailable")
        async with self._locks.setdefault(serial, asyncio.Lock()):
            await self._stop_locked(serial)
        self._notify()

    async def async_close(self) -> None:
        if self._close_task is None:
            self._closed = True
            self._close_task = asyncio.create_task(self._async_close_resources())
        await asyncio.shield(self._close_task)

    async def _async_close_resources(self) -> None:
        speech = tuple(self._speech_tasks)
        for task in speech:
            task.cancel()
        if speech:
            await asyncio.gather(*speech, return_exceptions=True)
        refresh, self._refresh_task = self._refresh_task, None
        if refresh:
            refresh.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await refresh
        for serial in tuple(self._locks):
            async with self._locks[serial]:
                await self._stop_locked(serial)
        if self._clock is not None:
            await self._clock.async_close()
        close = getattr(self.backend, "async_close", None)
        if callable(close):
            await close()
        self._listeners.clear()
