"""Bounded HTTP → decoder/resampler → CBR Opus pipeline."""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import io
import math
import struct
import threading
import wave
from collections.abc import Coroutine
from pathlib import Path
from typing import Any, TypeVar
from urllib.parse import urlsplit

import httpx

from ..exceptions import SberError

RATE = 48_000
SAMPLES = 960
PACKET_BYTES = 160
OUTPUT_PACKETS = 8
INPUT_CHUNKS = 4
CHUNK_BYTES = 4_096

_T = TypeVar("_T")


class AudioSourceError(SberError):
    """The audio source cannot be read or decoded."""


class CodecUnavailableError(AudioSourceError):
    """The required PyAV/libopus codec is unavailable."""


class _Stopped(Exception):
    """Internal cooperative worker cancellation."""


class _AudioRequestURL(httpx.URL):
    """Keep the complete wire URL while hiding credentials in string displays.

    HTTPX logs ``request.url`` before response hooks run. A URL attached only
    to this media request therefore protects its INFO log and exception repr
    without mutating the shared client's hooks or global logging. Transport
    components, URL equality and relative redirects still use the real URL.

    Keep scheme/host/path in the display: HTTPX's cookie compatibility layer
    parses that display to determine cookie domains and paths. Query strings,
    fragments and userinfo are presentation-only redacted; the raw properties
    remain sensitive and must only be used for transport and URL processing.
    """

    def __str__(self) -> str:
        return str(httpx.URL(self).copy_with(userinfo=b"", query=None, fragment=None))

    def __repr__(self) -> str:
        return f"_AudioRequestURL({str(self)!r})"

    def __eq__(self, other: object) -> bool:
        return httpx.URL(self) == other

    def __hash__(self) -> int:
        return hash(httpx.URL(self))

    def copy_with(self, **kwargs: Any) -> _AudioRequestURL:
        return _AudioRequestURL(httpx.URL(self).copy_with(**kwargs))

    def join(self, url: httpx.URL | str) -> _AudioRequestURL:
        # URL.join normally uses str(self), which would discard signatures.
        return _AudioRequestURL(httpx.URL(self).join(httpx.URL(url)))


def _encoder() -> Any:
    """Construct an encoder with the exact native receiver's wire profile."""
    try:
        import av

        encoder = av.CodecContext.create("libopus", "w")
        encoder.sample_rate = RATE
        encoder.layout = "stereo"
        encoder.format = "s16"
        encoder.bit_rate = 64_000
        encoder.options = {"vbr": "off", "frame_duration": "20", "application": "audio"}
        encoder.open()
        return encoder
    except Exception:
        raise CodecUnavailableError("PyAV with the libopus audio encoder is unavailable") from None


def codec_available() -> bool:
    """Probe PyAV/libopus explicitly; call from a worker thread in async apps."""
    try:
        _encoder()
    except CodecUnavailableError:
        return False
    return True


async def async_codec_available() -> bool:
    """Probe without importing or initializing native codecs on the event loop."""
    return await asyncio.to_thread(codec_available)


class _Reader(io.RawIOBase):
    """Expose bounded async HTTP chunks as a non-seekable synchronous file."""

    def __init__(self, owner: AudioStream) -> None:
        super().__init__()
        self._owner = owner
        self._pending = b""
        self._eof = False

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def read(self, size: int = -1) -> bytes:
        if self._owner._stop.is_set():
            raise _Stopped
        if not self._pending and not self._eof:
            self._pending = self._owner._wait(self._owner._input.get())
            self._eof = not self._pending
        limit = size if size >= 0 else CHUNK_BYTES
        data, self._pending = self._pending[:limit], self._pending[limit:]
        if self._eof and self._owner._source_error is not None:
            raise self._owner._source_error
        return data


class AudioStream:
    """Single-consumer async iterator of raw 160-byte stereo Opus packets.

    Strings are HTTP(S) URLs and require an injected ``httpx.AsyncClient``.
    ``Path`` and ``BytesIO`` are explicit trusted local sources, for controlled
    fixtures and the built-in test tone. A URL is never handed to FFmpeg.
    ``async_aclose`` must be awaited on early exit; an async context manager
    provides that lifecycle automatically. Position measures consumed packets.
    """

    def __init__(
        self,
        source: str | Path | io.BytesIO,
        *,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        if isinstance(source, str):
            try:
                parsed = urlsplit(source)
            except ValueError:
                raise AudioSourceError("Invalid HTTP(S) audio URL") from None
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise AudioSourceError("Only HTTP(S) audio URLs are supported")
            if http is None:
                raise AudioSourceError("HTTP audio requires an injected HTTP client")
        elif not isinstance(source, Path | io.BytesIO):
            raise AudioSourceError("Unsupported audio source")
        self._source = source
        self._http = http
        self._input: asyncio.Queue[bytes] = asyncio.Queue(maxsize=INPUT_CHUNKS)
        self._output: asyncio.Queue[bytes | Exception | None] = asyncio.Queue(
            maxsize=OUTPUT_PACKETS
        )
        self._stop = threading.Event()
        self._future_lock = threading.Lock()
        self._futures: set[concurrent.futures.Future[Any]] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._worker: threading.Thread | None = None
        self._feeder: asyncio.Task[None] | None = None
        self._close_task: asyncio.Task[None] | None = None
        self._source_error: AudioSourceError | None = None
        self._closed = False
        self._packets = 0
        self.title: str | None = None
        self.duration: float | None = None

    @classmethod
    def test_tone(cls) -> AudioStream:
        """Build a quiet 300ms sine test signal, with a short fade at each end."""
        output = io.BytesIO()
        total = RATE * 3 // 10
        with wave.open(output, "wb") as writer:
            writer.setnchannels(2)
            writer.setsampwidth(2)
            writer.setframerate(RATE)
            pcm = bytearray()
            for sample in range(total):
                fade = min(1.0, sample / 480, (total - sample - 1) / 480)
                value = round(2600 * fade * math.sin(2 * math.pi * 440 * sample / RATE))
                pcm.extend(struct.pack("<hh", value, value))
            writer.writeframes(pcm)
        output.seek(0)
        return cls(output)

    @property
    def closed(self) -> bool:
        """Whether the stream has been stopped or exhausted."""
        return self._closed

    @property
    def position(self) -> float:
        """Seconds delivered to the consumer, excluding known encoder padding."""
        position = self._packets * SAMPLES / RATE
        return min(position, self.duration) if self.duration is not None else position

    @property
    def buffered_packets(self) -> int:
        """Number of ready packets, bounded to 160ms of audio."""
        return self._output.qsize()

    def __aiter__(self) -> AudioStream:
        return self

    async def __anext__(self) -> bytes:
        if self._closed:
            raise StopAsyncIteration
        if self._worker is None:
            self._loop = asyncio.get_running_loop()
            if isinstance(self._source, str):
                self._feeder = asyncio.create_task(self._feed(), name="sberhome-audio-http")
            self._worker = threading.Thread(
                target=self._run, name="sberhome-audio-codec", daemon=True
            )
            self._worker.start()
        try:
            item = await self._output.get()
        except asyncio.CancelledError:
            await self.async_aclose()
            raise
        if item is None or isinstance(item, Exception):
            await self.async_aclose()
            if isinstance(item, Exception):
                raise item
            raise StopAsyncIteration
        self._packets += 1
        return item

    async def __aenter__(self) -> AudioStream:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.async_aclose()

    async def async_aclose(self) -> None:
        """Cancel request, unblock both queue directions, and join the decoder."""
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close())
        await asyncio.shield(self._close_task)

    async def _close(self) -> None:
        self._closed = True
        self._stop.set()
        if self._feeder is not None:
            self._feeder.cancel()
        with self._future_lock:
            for future in self._futures:
                future.cancel()
        while not self._output.empty():
            self._output.get_nowait()
        self._output.put_nowait(None)
        if self._feeder is not None:
            await asyncio.gather(self._feeder, return_exceptions=True)
        if self._worker is not None:
            await asyncio.to_thread(self._worker.join)

    def _wait(self, coroutine: Coroutine[Any, Any, _T]) -> _T:
        """Bridge a worker wait to the event loop with explicit cancellation."""
        assert self._loop is not None
        with self._future_lock:
            if self._stop.is_set():
                coroutine.close()
                raise _Stopped
            future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
            self._futures.add(future)
        try:
            return future.result()
        except concurrent.futures.CancelledError:
            raise _Stopped from None
        finally:
            with self._future_lock:
                self._futures.discard(future)

    async def _feed(self) -> None:
        assert self._http is not None and isinstance(self._source, str)
        try:
            request = self._http.build_request("GET", self._source)
            redirects = 0
            while True:
                # HTTPX creates plain URLs for redirect Requests. Wrap each
                # request before send so every hop has a safe log display.
                request.url = _AudioRequestURL(request.url)
                if redirects:
                    # next_request already applies HTTPX's origin checks and
                    # strips Authorization on cross-origin redirects. Do not
                    # reapply client-level auth to the redirected destination.
                    response = await self._http.send(
                        request, stream=True, follow_redirects=False, auth=None
                    )
                else:
                    response = await self._http.send(request, stream=True, follow_redirects=False)
                try:
                    if response.next_request is None:
                        response.raise_for_status()
                        async for chunk in response.aiter_bytes(CHUNK_BYTES):
                            await self._input.put(chunk)
                        break
                    if redirects >= self._http.max_redirects:
                        raise AudioSourceError("Too many redirects for the HTTP audio source")
                    request = response.next_request
                    redirects += 1
                finally:
                    await response.aclose()
        except asyncio.CancelledError:
            raise
        except Exception:
            self._source_error = AudioSourceError("Unable to read the HTTP audio source")
        await self._input.put(b"")

    def _emit(self, encoder: Any, frame: Any) -> None:
        for packet in encoder.encode(frame):
            if packet.size != PACKET_BYTES:
                raise AudioSourceError(
                    "Audio encoder did not produce the required fixed CBR packets"
                )
            self._wait(self._output.put(bytes(packet)))

    def _run(self) -> None:
        try:
            encoder = _encoder()
            import av

            source = _Reader(self) if isinstance(self._source, str) else self._source
            with av.open(
                source,
                mode="r",
                options={
                    "probesize": "32768",
                    "analyzeduration": "500000",
                    # Keep nested playlist/protocol I/O out of FFmpeg: only the
                    # injected HTTP client may fetch network resources.
                    "format_whitelist": "mp3,wav,ogg,flac",
                },
            ) as container:
                if not container.streams.audio:
                    raise AudioSourceError("The source contains no supported audio stream")
                stream = container.streams.audio[0]
                self.title = container.metadata.get("title") or stream.metadata.get("title")
                if stream.duration is not None and stream.time_base is not None:
                    self.duration = float(stream.duration * stream.time_base)
                elif container.duration is not None:
                    self.duration = container.duration / av.time_base
                resampler = av.AudioResampler(format="s16", layout="stereo", rate=RATE)
                fifo = av.AudioFifo()
                decoded = False
                for frame in container.decode(stream):
                    if self._stop.is_set():
                        raise _Stopped
                    decoded = True
                    for normalized in resampler.resample(frame):
                        normalized.pts = None
                        fifo.write(normalized)
                        while fifo.samples >= SAMPLES:
                            self._emit(encoder, fifo.read(SAMPLES))
                for normalized in resampler.resample(None):
                    normalized.pts = None
                    fifo.write(normalized)
                while fifo.samples >= SAMPLES:
                    self._emit(encoder, fifo.read(SAMPLES))
                if fifo.samples:
                    tail = fifo.read(fifo.samples)
                    assert tail is not None
                    padded = av.AudioFrame(format="s16", layout="stereo", samples=SAMPLES)
                    padded.sample_rate = RATE
                    for plane, original in zip(padded.planes, tail.planes, strict=True):
                        plane.update(
                            bytes(original)[: tail.samples * 4].ljust(plane.buffer_size, b"\x00")
                        )
                    self._emit(encoder, padded)
                if not decoded:
                    raise AudioSourceError("The source contains no decodable audio")
                self._emit(encoder, None)
            self._wait(self._output.put(None))
        except _Stopped:
            pass
        except Exception as error:
            if not self._stop.is_set():
                safe = (
                    error
                    if isinstance(error, AudioSourceError)
                    else AudioSourceError("Unable to decode the audio source")
                )
                with contextlib.suppress(_Stopped):
                    self._wait(self._output.put(safe))
