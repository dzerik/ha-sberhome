"""Authenticated native SberCast Request9 voice input over a single pinned socket."""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass

from .errors import CastProtocolError
from .transport import CastWebSocket
from .wire import field, fields

FRAME_BYTES = 640
MAX_PCM_BYTES = 960_000
START_TIMEOUT = 5.0
ANSWER_GRACE = 7.0
CANCEL_TIMEOUT = 1.0

_START, _SEND, _CANCEL = 1, 2, 3
_LISTENING, _COMPLETE, _ENDED, _CANCELLED = 2, 3, 4, 5


@dataclass(frozen=True)
class VoiceCommandResult:
    """Receiver conversation status and locally transmitted PCM counts."""

    status: int
    samples_sent: int
    packets_sent: int


def validate_pcm(pcm: bytes) -> None:
    """Require a nonempty, even buffer of at most 30 seconds at 16 kHz."""
    if not isinstance(pcm, bytes) or not 0 < len(pcm) <= MAX_PCM_BYTES or len(pcm) % 2:
        raise ValueError("Expected 1 to 480000 mono PCM16 samples")


def _nested(message: dict[int, int | bytes], number: int) -> dict[int, int | bytes]:
    raw = message.get(number)
    if not isinstance(raw, bytes):
        raise CastProtocolError("Missing or invalid SberCast voice payload")
    return fields(raw)


def _service_reply(env: dict[int, int | bytes], mid: bytes, source_id: str) -> bytes | None:
    rpc = _nested(env, 5)
    if set(rpc) == {3}:
        response = field(3, field(1, b""))
    elif set(rpc) == {10}:
        product, _, serial = source_id.partition("_")
        info = field(2, product.encode()) + field(3, b"SberHome audio") + field(5, serial.encode())
        metadata = field(1, info)
        result = field(1, 1) + field(2, metadata) + field(3, time.time_ns() // 1_000_000)
        response = field(10, result)
    else:
        return None
    envelope = field(1, 2) + field(2, mid) + field(5, response) + field(10, 0)
    return envelope + field(9, 1) if env.get(9) == 1 else envelope


class VoiceTransport:
    """Pace SENDs while servicing peer RPCs and delayed, possibly reordered replies."""

    def __init__(self, ws: CastWebSocket, token: str, source_id: str) -> None:
        self._ws = ws
        self._identity = field(3, token.encode()) + field(6, 0) + field(7, b"SberHome audio")
        self._identity += field(10, 1) + field(11, source_id.encode())
        self._source_id = source_id
        self._pending: dict[bytes, int] = {}
        self._session = 0
        self._status = 0
        self._cancelled = False

    async def _send(self, action: int, data: bytes = b"") -> None:
        mid = str(uuid.uuid4()).encode()
        request = field(1, action) + field(2, 1) + field(4, 1)
        if self._session:
            request += field(7, self._session)
        if data:
            request += field(3, data)
        self._pending[mid] = action
        envelope = field(1, 2) + field(2, mid) + field(5, field(9, request))
        await self._ws.send(envelope + self._identity)

    async def _dispatch(self, raw: bytes | str) -> None:
        if not isinstance(raw, bytes):
            return
        env = fields(raw)
        mid = env.get(2)
        if not isinstance(mid, bytes) or not 0 < len(mid) <= 128:
            return
        if env.get(1) == 2 and env.get(10) == 1:
            response = _service_reply(env, mid, self._source_id)
            if response is not None:
                async with asyncio.timeout(START_TIMEOUT):
                    await self._ws.send(response)
            return
        action = self._pending.pop(mid, None)
        if action is None:
            return
        if env.get(1) != 2 or env.get(10, 0) != 0 or env.get(3, 0) != 0:
            raise CastProtocolError("Receiver rejected SberCast voice request")
        voice = _nested(_nested(env, 5), 9)
        status, session = voice.get(2), voice.get(4)
        if voice.get(1) != action or voice.get(5, 0) not in (0, 1):
            raise CastProtocolError("Invalid SberCast voice response")
        if not isinstance(session, int) or not 0 < session < 2**63:
            raise CastProtocolError("Invalid SberCast voice session")
        if self._session and session != self._session:
            raise CastProtocolError("Mismatched SberCast voice session")
        if action == _START and status == _LISTENING:
            self._session = session
            self._status = _LISTENING
        elif action == _SEND and status in (_LISTENING, _COMPLETE, _ENDED):
            assert isinstance(status, int)
            self._status = max(self._status, status)
        elif action == _CANCEL and status in (_ENDED, _CANCELLED):
            self._cancelled = True
        else:
            raise CastProtocolError("Unexpected SberCast voice conversation status")

    async def _receive_until(
        self, deadline: float, finished: Callable[[], bool], *, pacing: bool = False
    ) -> None:
        loop = asyncio.get_running_loop()
        while not finished() and loop.time() < deadline:
            timeout = asyncio.timeout_at(deadline)
            try:
                async with timeout:
                    raw = await self._ws.recv()
                    if pacing:
                        # A frame interval schedules PCM; it must not cancel a peer RPC.
                        # _dispatch separately bounds the service send by START_TIMEOUT.
                        timeout.reschedule(None)
                    await self._dispatch(raw)
            except TimeoutError:
                if timeout.expired():
                    return
                raise

    async def _stream(self, pcm: bytes) -> VoiceCommandResult:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + START_TIMEOUT
        async with asyncio.timeout_at(deadline):
            await self._send(_START)
        await self._receive_until(deadline, lambda: self._session != 0)
        if not self._session:
            raise CastProtocolError("SberCast voice START acknowledgment timed out")

        sent = packets = 0
        for offset in range(0, len(pcm), FRAME_BYTES):
            frame = pcm[offset : offset + FRAME_BYTES]
            async with asyncio.timeout(START_TIMEOUT):
                await self._send(_SEND, frame)
            sent += len(frame)
            packets += 1
            deadline = loop.time() + len(frame) / 32_000
            await self._receive_until(deadline, lambda: self._status >= _COMPLETE, pacing=True)
            if self._status >= _COMPLETE:
                break

        # A late VAD result must not consume the assistant's answer window.
        await self._receive_until(loop.time() + START_TIMEOUT, lambda: self._status >= _COMPLETE)
        if self._status < _COMPLETE:
            raise CastProtocolError("SberCast voice completion acknowledgment timed out")
        # LISTENING_COMPLETE still allows Salute to speak; keep answering peer RPCs.
        await self._receive_until(
            loop.time() + ANSWER_GRACE,
            lambda: self._status == _ENDED and not self._pending,
        )
        if self._status not in (_COMPLETE, _ENDED) or self._pending:
            raise CastProtocolError("SberCast voice completion acknowledgment timed out")
        return VoiceCommandResult(self._status, sent // 2, packets)

    async def _cleanup(self) -> None:
        try:
            deadline = asyncio.get_running_loop().time() + CANCEL_TIMEOUT
            async with asyncio.timeout_at(deadline):
                await self._send(_CANCEL)
            await self._receive_until(deadline, lambda: self._cancelled)
            if not self._cancelled:
                raise CastProtocolError("SberCast voice CANCEL acknowledgment timed out")
        finally:
            await self._ws.close()

    async def _finish(self) -> None:
        cleanup = asyncio.create_task(self._cleanup())
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            # Join even if stop/unload cancels the owner repeatedly.
            while not cleanup.done():
                with suppress(asyncio.CancelledError, Exception):
                    await asyncio.shield(cleanup)
            if not cleanup.cancelled():
                cleanup.exception()
            raise

    async def run(self, pcm: bytes) -> VoiceCommandResult:
        try:
            result = await self._stream(pcm)
        except BaseException:
            with suppress(Exception):
                await self._finish()
            raise
        await self._finish()
        return result
