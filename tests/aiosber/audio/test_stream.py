"""Real codec tests: fixed wire packets, streaming backpressure and cancellation."""

from __future__ import annotations

import asyncio
import io
import math
import struct
import wave
from pathlib import Path

import httpx
import pytest


def wav_bytes(*, rate: int = 48000, channels: int = 2, seconds: float = 0.073) -> bytes:
    """Produce a deterministic audible PCM fixture without external media tools."""
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        samples = [
            int(5000 * math.sin(2 * math.pi * 440 * n / rate)) for n in range(round(rate * seconds))
        ]
        writer.writeframes(b"".join(struct.pack("<h", sample) * channels for sample in samples))
    return output.getvalue()


@pytest.mark.parametrize("rate,channels", [(48000, 2), (44100, 1), (16000, 1)])
async def test_real_opus_is_stereo_20ms_cbr_including_partial_tail(
    tmp_path: Path, rate: int, channels: int
) -> None:
    """A VBR or unpadded implementation fails this wire-level invariant."""
    import av

    from custom_components.sberhome.aiosber.audio import AudioStream, codec_available

    source = tmp_path / "not-an-audio-extension.bin"
    source.write_bytes(wav_bytes(rate=rate, channels=channels))
    stream = AudioStream(source)
    async with stream:
        packets = [packet async for packet in stream]
    assert codec_available()
    assert len(packets) >= 4  # 73ms requires four complete 20ms frames.
    assert {len(packet) for packet in packets} == {160}
    decoder = av.CodecContext.create("opus", "r")
    decoded = [frame for packet in packets for frame in decoder.decode(av.Packet(packet))]
    assert {frame.sample_rate for frame in decoded} == {48000}
    assert {frame.samples for frame in decoded} == {960}
    assert {frame.layout.name for frame in decoded} == {"stereo"}
    normalized = av.AudioResampler(format="s16", layout="stereo", rate=48000)
    pcm = b"".join(
        bytes(part.planes[0])[: part.samples * 4]
        for frame in decoded
        for part in normalized.resample(frame)
    )
    values = struct.unpack(f"<{len(pcm) // 2}h", pcm)
    # A packet-shaped silence stream or loud corrupt output must fail too.
    for channel in (values[0::2], values[1::2]):
        rms = math.sqrt(sum(sample * sample for sample in channel) / len(channel))
        assert 1000 < rms < 6000
    assert stream.duration == pytest.approx(0.073, abs=1 / rate)
    assert stream.position == pytest.approx(stream.duration)
    assert stream.closed


class ChunkedResponse(httpx.AsyncByteStream):
    """Finite or stalled response with observable resource closure."""

    def __init__(self, content: bytes, *, stall: bool = False) -> None:
        self.content = content
        self.stall = stall
        self.received = 0
        self.closed = asyncio.Event()

    async def __aiter__(self):
        for offset in range(0, len(self.content), 4096):
            chunk = self.content[offset : offset + 4096]
            self.received += len(chunk)
            yield chunk
            await asyncio.sleep(0)
        if self.stall:
            await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed.set()


async def test_http_sniffs_content_and_preserves_injected_client() -> None:
    from custom_components.sberhome.aiosber.audio import AudioStream

    body = ChunkedResponse(wav_bytes(rate=22050, channels=1))
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda req: httpx.Response(200, stream=body, headers={"Content-Type": "text/plain"})
        )
    ) as client:
        async with AudioStream(
            "https://example.test/no-extension?token=private", http=client
        ) as stream:
            packets = [packet async for packet in stream]
        assert packets and {len(packet) for packet in packets} == {160}
        assert body.closed.is_set()
        assert not client.is_closed


async def test_slow_consumer_bounds_download_and_stop_unblocks_producer() -> None:
    from custom_components.sberhome.aiosber.audio import AudioStream

    body = ChunkedResponse(wav_bytes(seconds=15))
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=body))
    ) as client:
        stream = AudioStream("https://example.test/stream", http=client)
        assert len(await anext(stream)) == 160
        await asyncio.sleep(0.1)
        assert stream.buffered_packets <= 8
        assert body.received < 500_000  # The 2.8MB file must remain mostly unread.
        await asyncio.wait_for(stream.async_aclose(), timeout=2)
        assert stream.closed
        assert body.closed.is_set()
        with pytest.raises(StopAsyncIteration):
            await anext(stream)


async def test_cancel_during_http_request_closes_decoder_and_request() -> None:
    from custom_components.sberhome.aiosber.audio import AudioStream

    requested = asyncio.Event()
    cancelled = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        requested.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
        raise AssertionError("unreachable")

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        stream = AudioStream("https://example.test/stream", http=client)
        pending = asyncio.create_task(anext(stream))
        await requested.wait()
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(pending, timeout=2)
        assert cancelled.is_set()
        assert stream.closed


async def test_stop_unblocks_decoder_waiting_for_more_radio_data() -> None:
    from custom_components.sberhome.aiosber.audio import AudioStream

    body = ChunkedResponse(b"ID3", stall=True)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=body))
    ) as client:
        stream = AudioStream("https://example.test/radio", http=client)
        pending = asyncio.create_task(anext(stream))
        await asyncio.sleep(0.05)
        await asyncio.wait_for(stream.async_aclose(), timeout=2)
        with pytest.raises(StopAsyncIteration):
            await asyncio.wait_for(pending, timeout=2)
        assert body.closed.is_set()


@pytest.mark.parametrize(
    "source", ["file:///etc/passwd", "rtsp://example.test/audio", "plain-path.wav"]
)
def test_only_explicit_http_or_controlled_paths_are_accepted(source: str) -> None:
    from custom_components.sberhome.aiosber.audio import AudioSourceError, AudioStream

    with pytest.raises(AudioSourceError):
        AudioStream(source)


async def test_invalid_audio_is_clear_and_never_exposes_media_url() -> None:
    from custom_components.sberhome.aiosber.audio import AudioSourceError, AudioStream

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, content=b"not audio"))
    ) as client:
        async with AudioStream("https://example.test/bad?secret=hidden", http=client) as stream:
            with pytest.raises(AudioSourceError) as error:
                await anext(stream)
        assert "secret" not in str(error.value)
        assert "example.test" not in str(error.value)


async def test_builtin_tone_is_short_real_cbr_audio() -> None:
    from custom_components.sberhome.aiosber.audio import AudioStream

    async with AudioStream.test_tone() as stream:
        packets = [packet async for packet in stream]
    assert 10 <= len(packets) <= 30
    assert {len(packet) for packet in packets} == {160}


def encoded_audio(format_name: str, codec_name: str, *, seconds: float = 0.21) -> bytes:
    """Produce each supported format through the same wheel, never a binary."""
    import av

    output = io.BytesIO()
    with (
        av.open(io.BytesIO(wav_bytes(seconds=seconds))) as source,
        av.open(output, mode="w", format=format_name) as container,
    ):
        container.metadata["title"] = "Deterministic fixture"
        stream = container.add_stream(codec_name, rate=48000)
        stream.layout = "stereo"
        if codec_name == "libopus":
            stream.options = {"vbr": "off"}
        elif codec_name == "vorbis":
            # PyAV 19 wheels retain the native Vorbis encoder/decoder but no
            # longer bundle optional libvorbis. Use the native fixture encoder.
            stream.options = {"strict": "experimental"}
        for frame in source.decode(audio=0):
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode(None):
            container.mux(packet)
    return output.getvalue()


@pytest.mark.parametrize(
    "format_name,codec_name",
    [("mp3", "libmp3lame"), ("ogg", "libopus"), ("ogg", "vorbis"), ("flac", "flac")],
)
async def test_real_supported_compressed_formats_and_metadata(
    format_name: str, codec_name: str
) -> None:
    from custom_components.sberhome.aiosber.audio import AudioStream

    async with AudioStream(io.BytesIO(encoded_audio(format_name, codec_name))) as stream:
        packets = [packet async for packet in stream]
    assert len(packets) >= 10
    assert {len(packet) for packet in packets} == {160}
    assert stream.title == "Deterministic fixture"


async def test_direct_mp3_radio_yields_audio_before_eof() -> None:
    from custom_components.sberhome.aiosber.audio import AudioStream

    body = ChunkedResponse(encoded_audio("mp3", "libmp3lame", seconds=1), stall=True)
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda req: httpx.Response(200, stream=body))
    ) as client:
        async with AudioStream("https://example.test/radio", http=client) as stream:
            packet = await asyncio.wait_for(anext(stream), timeout=1)
            assert len(packet) == 160
            assert stream.duration is None  # Unknown live duration must stay unknown.
        assert body.closed.is_set()


async def test_playlists_cannot_make_ffmpeg_open_secondary_sources(tmp_path: Path) -> None:
    from custom_components.sberhome.aiosber.audio import AudioSourceError, AudioStream

    (tmp_path / "audio.wav").write_bytes(wav_bytes())
    source = tmp_path / "playlist.ffconcat"
    source.write_text("ffconcat version 1.0\nfile 'audio.wav'\n")
    async with AudioStream(source) as stream:
        with pytest.raises(AudioSourceError):
            await anext(stream)


async def test_missing_native_codec_is_reported_without_breaking_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import builtins

    from custom_components.sberhome.aiosber.audio import (
        AudioStream,
        CodecUnavailableError,
        async_codec_available,
        codec_available,
    )

    original_import = builtins.__import__

    def without_av(name, *args, **kwargs):
        if name == "av":
            raise ImportError("No native codec available")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", without_av)
    assert not codec_available()
    assert not await async_codec_available()
    async with AudioStream.test_tone() as stream:
        with pytest.raises(CodecUnavailableError, match="PyAV"):
            await anext(stream)


async def test_async_codec_probe_does_not_block_loop() -> None:
    from custom_components.sberhome.aiosber.audio import async_codec_available

    assert await async_codec_available()


@pytest.mark.parametrize("source", ["https://example.test/no-client", 123])
def test_source_requires_explicit_transport_or_local_type(source) -> None:
    from custom_components.sberhome.aiosber.audio import AudioSourceError, AudioStream

    with pytest.raises(AudioSourceError):
        AudioStream(source)


@pytest.mark.parametrize("failure", ["status", "connection", "midstream"])
async def test_http_errors_are_propagated_safely_and_response_closes(failure: str) -> None:
    from custom_components.sberhome.aiosber.audio import AudioSourceError, AudioStream

    class BrokenResponse(ChunkedResponse):
        async def __aiter__(self):
            yield b"RIFF"
            raise httpx.ReadError("private source URL")

    body = BrokenResponse(b"")

    def handler(request: httpx.Request) -> httpx.Response:
        if failure == "connection":
            raise httpx.ConnectError("private source URL")
        return httpx.Response(403 if failure == "status" else 200, stream=body)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        async with AudioStream("https://example.test/secret?token=private", http=client) as stream:
            with pytest.raises(AudioSourceError) as error:
                await anext(stream)
        assert "private" not in str(error.value)
        if failure != "connection":
            assert body.closed.is_set()


async def test_zero_sample_audio_reports_error() -> None:
    from custom_components.sberhome.aiosber.audio import AudioSourceError, AudioStream

    async with AudioStream(io.BytesIO(wav_bytes(seconds=0))) as stream:
        with pytest.raises(AudioSourceError, match="decodable"):
            await anext(stream)


async def test_unstarted_stream_can_be_closed_twice() -> None:
    from custom_components.sberhome.aiosber.audio import AudioStream

    stream = AudioStream.test_tone()
    await stream.async_aclose()
    await stream.async_aclose()
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


async def test_exact_resampled_frame_keeps_resampler_tail() -> None:
    from custom_components.sberhome.aiosber.audio import AudioStream

    async with AudioStream(io.BytesIO(wav_bytes(rate=16000, channels=1, seconds=0.02))) as stream:
        packets = [packet async for packet in stream]
    assert len(packets) == 2  # One full PCM frame plus the Opus encoder delay.
    assert {len(packet) for packet in packets} == {160}


async def test_container_without_audio_is_reported() -> None:
    import av

    from custom_components.sberhome.aiosber.audio import AudioSourceError, AudioStream

    output = io.BytesIO()
    with av.open(output, mode="w", format="ogg") as container:
        stream = container.add_stream("libvpx", rate=1)
        stream.width = stream.height = 16
        stream.pix_fmt = "yuv420p"
        frame = av.VideoFrame(16, 16, "yuv420p")
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        for packet in [*stream.encode(frame), *stream.encode(None)]:
            container.mux(packet)
    async with AudioStream(io.BytesIO(output.getvalue())) as audio:
        with pytest.raises(AudioSourceError, match="no supported audio"):
            await anext(audio)


async def test_encoder_profile_drift_fails_instead_of_sending_incompatible_packets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import av

    from custom_components.sberhome.aiosber.audio import AudioSourceError, AudioStream
    from custom_components.sberhome.aiosber.audio import stream as codec_module

    def incompatible_encoder():
        encoder = av.CodecContext.create("libopus", "w")
        encoder.sample_rate = 48000
        encoder.layout = "stereo"
        encoder.format = "s16"
        encoder.bit_rate = 96000
        encoder.open()
        return encoder

    monkeypatch.setattr(codec_module, "_encoder", incompatible_encoder)
    async with AudioStream.test_tone() as stream:
        with pytest.raises(AudioSourceError, match="fixed CBR"):
            await anext(stream)


async def test_stop_during_native_encode_joins_worker_without_emitting_late_packet(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import threading

    from custom_components.sberhome.aiosber.audio import AudioStream
    from custom_components.sberhome.aiosber.audio import stream as codec_module

    entered = threading.Event()
    release = threading.Event()
    original_factory = codec_module._encoder

    class PausedEncoder:
        def __init__(self) -> None:
            self.encoder = original_factory()

        def encode(self, frame):
            packets = self.encoder.encode(frame)
            if packets:
                entered.set()
                assert release.wait(2)
            return packets

    monkeypatch.setattr(codec_module, "_encoder", PausedEncoder)
    stream = AudioStream.test_tone()
    pending = asyncio.create_task(anext(stream))
    try:
        assert await asyncio.to_thread(entered.wait, 1)
        closing = asyncio.create_task(stream.async_aclose())
        await asyncio.sleep(0.01)
    finally:
        release.set()
    await asyncio.wait_for(closing, timeout=1)
    with pytest.raises(StopAsyncIteration):
        await pending
    assert stream.position == 0


def test_malformed_url_is_reported_as_audio_source_error() -> None:
    from custom_components.sberhome.aiosber.audio import AudioSourceError, AudioStream

    with pytest.raises(AudioSourceError):
        AudioStream("http://[invalid-ipv6")
