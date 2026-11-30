"""Cancellable single-owner Start/Alive/Stop160 session and paced Opus sender."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ssl
import time
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import suppress
from dataclasses import dataclass

from . import wire
from .backend import CastDevice, token_expiry, validate_source_id
from .clock import ClockLease, StarPtpClock, validate_host
from .errors import CastAuthError, CastCertificateError, CastProtocolError
from .transport import (
    AudioDatagram,
    CastWebSocket,
    DatagramFactory,
    WebSocketFactory,
    default_datagram,
    default_websocket,
    pinned_context,
)

COMMAND_TIMEOUT = 4.0
STOP_TIMEOUT = 1.0


@dataclass(frozen=True)
class CastCounters:
    """Local send counts, never proof of acoustic playback."""

    frames_sent: int = 0
    bytes_sent: int = 0


class SberCastSession:
    """One session; the caller serializes replacement with async_stop/async_close.

    A shared StarPtpClock supports concurrent independent receivers without
    global caches or competing UDP10001 listeners. Frames are consumed one at a
    time; a cancelled source is closed and Stop is attempted even after a lost
    Start ACK. There is no replay/reconnect after a network error.
    """

    def __init__(
        self,
        host: str,
        device: CastDevice,
        source_id: str,
        *,
        ws_factory: WebSocketFactory = default_websocket,
        datagram_factory: DatagramFactory = default_datagram,
        clock: StarPtpClock | None = None,
    ) -> None:
        self._host = validate_host(host)
        validate_source_id(source_id)
        self._device = device
        self._source_id = source_id
        self._ws_factory = ws_factory
        self._datagram_factory = datagram_factory
        self._clock = clock if clock is not None else StarPtpClock()
        self._owner: asyncio.Task[None] | None = None
        self._closed = False
        self._counters = CastCounters()
        self._exchange_lock = asyncio.Lock()

    @property
    def counters(self) -> CastCounters:
        """Read-only counters for the current or most recently completed transfer."""
        return self._counters

    async def _connect(self) -> CastWebSocket:
        if token_expiry(self._device.token) <= time.time():
            raise CastAuthError("SberCast authorization has expired")
        try:
            context = await asyncio.to_thread(pinned_context, self._device.certificate)
            async with asyncio.timeout(5):
                ws = await self._ws_factory(self._host, context)
        except (ValueError, ssl.SSLError):
            raise CastCertificateError("Audio peer certificate could not be verified") from None
        if not hmac.compare_digest(
            hashlib.sha256(ws.peer_certificate).hexdigest(), self._device.fingerprint
        ):
            await ws.close()
            raise CastCertificateError("Audio peer certificate does not match the backend")
        return ws

    async def async_probe(self) -> None:
        """Verify WSS reachability and trust without starting UDP or any audio."""
        if self._closed or self._owner is not None:
            raise RuntimeError("Audio session is closed or busy")
        ws = await self._connect()
        await ws.close()

    async def _exchange(self, ws: CastWebSocket, payload: bytes, timeout: float) -> None:
        message_id = str(uuid.uuid4()).encode()
        async with self._exchange_lock:
            try:
                async with asyncio.timeout(timeout):
                    await ws.send(
                        wire.envelope(payload, self._device.token, self._source_id, message_id)
                    )
                    while True:
                        result = wire.ack(await ws.recv(), message_id)
                        if result is not None:
                            break
            except TimeoutError:
                raise CastProtocolError("Audio command acknowledgement timed out") from None
            if result:
                raise CastProtocolError("Audio command rejected by receiver")

    async def _alive(self, ws: CastWebSocket, ids: bytes) -> None:
        while True:
            await asyncio.sleep(3)
            await self._exchange(ws, ids + wire.field(6, b""), COMMAND_TIMEOUT)

    async def _send(
        self,
        frames: AsyncIterator[bytes],
        udp: AudioDatagram,
        lease: ClockLease,
        start_time: float,
        on_progress: Callable[[int], None] | None,
    ) -> None:
        await asyncio.sleep(0.5)  # ACK precedes native asynchronous receiver initialization.
        send_start = time.monotonic()
        async for frame in frames:
            # Refuse stale clocks instead of sustaining a long stream after lost sync.
            _ = lease.estimate
            index = self._counters.frames_sent
            await asyncio.sleep(max(0, send_start + index * 0.02 - time.monotonic()))
            await udp.async_send(wire.audio_packet(frame, index))
            self._counters = CastCounters(index + 1, (index + 1) * 168)
            if on_progress is not None:
                on_progress(index + 1)
        # The receiver plays later than packet transmission; EOF must not cut off the tail.
        if self._counters.frames_sent:
            await asyncio.sleep(
                max(0, start_time + self._counters.frames_sent * 0.02 - time.monotonic())
            )

    async def async_play(
        self,
        frames: AsyncIterator[bytes],
        *,
        on_progress: Callable[[int], None] | None = None,
    ) -> None:
        """Run until EOF/Stop; progress counts sent frames, not audible samples."""
        if self._closed or self._owner is not None:
            raise RuntimeError("Audio session is closed or busy")
        self._owner = asyncio.current_task()
        self._counters = CastCounters()
        ws: CastWebSocket | None = None
        udp: AudioDatagram | None = None
        lease: ClockLease | None = None
        jobs: list[asyncio.Task[None]] = []
        session_id = str(uuid.uuid4())
        ids = wire.session_ids(self._source_id, session_id)
        stop_needed = False
        succeeded = False
        try:
            ws = await self._connect()
            lease = await self._clock.async_acquire(self._host)
            udp = await self._datagram_factory(self._host)
            start_time = time.monotonic() + 0.910
            start = wire.start_payload(
                udp.local_ip,
                udp.port,
                session_id,
                self._device.canonical_id,
                lease.estimate.offset_us,
                int(start_time * 1000),
            )
            stop_needed = True
            await self._exchange(ws, ids + wire.field(4, start), COMMAND_TIMEOUT)
            sender = asyncio.create_task(self._send(frames, udp, lease, start_time, on_progress))
            alive = asyncio.create_task(self._alive(ws, ids))
            jobs = [sender, alive]
            done, _ = await asyncio.wait(jobs, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
            succeeded = True
        except (CastAuthError, CastProtocolError):
            raise
        except Exception:
            raise CastProtocolError("Local audio transport failed") from None
        finally:

            async def cleanup() -> None:
                for job in jobs:
                    job.cancel()
                if jobs:
                    await asyncio.gather(*jobs, return_exceptions=True)
                stop_error: Exception | None = None
                if stop_needed and ws is not None:
                    try:
                        await self._exchange(
                            ws, ids + wire.field(5, wire.field(1, b"")), STOP_TIMEOUT
                        )
                    except Exception as error:
                        stop_error = error
                try:
                    close = getattr(frames, "aclose", None)
                    if close is not None:
                        await close()
                finally:
                    try:
                        if udp is not None:
                            udp.close()
                    finally:
                        try:
                            if lease is not None:
                                await lease.async_close()
                        finally:
                            if ws is not None:
                                await ws.close()
                if stop_error is not None and succeeded:
                    raise CastProtocolError("Audio stop acknowledgement failed") from None

            cleanup_task = asyncio.create_task(cleanup())
            try:
                try:
                    await asyncio.shield(cleanup_task)
                except asyncio.CancelledError:
                    await cleanup_task
                    raise
            finally:
                self._owner = None

    async def async_stop(self) -> None:
        """Cancel preparation/streaming and wait until all resources are released."""
        task = self._owner
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def async_close(self) -> None:
        """Permanently close this session; the injected clock remains owner-managed."""
        self._closed = True
        await self.async_stop()
