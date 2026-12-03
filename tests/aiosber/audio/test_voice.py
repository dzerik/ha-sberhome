"""Voice commands must normalize real browser/TTS audio without unbounded decoding."""

from __future__ import annotations

import io
import math
import struct
import wave

import pytest

from custom_components.sberhome.aiosber.audio.stream import AudioSourceError


def wav(*, rate: int = 16000, channels: int = 1, seconds: float = 0.073) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        writer.writeframes(
            b"".join(
                struct.pack("<h", round(6000 * math.sin(2 * math.pi * 440 * n / rate))) * channels
                for n in range(round(rate * seconds))
            )
        )
    return output.getvalue()


@pytest.mark.parametrize("rate,channels", [(16000, 1), (44100, 2), (48000, 2)])
def test_normalizes_real_audio_and_flushes_partial_tail(rate: int, channels: int) -> None:
    from custom_components.sberhome.aiosber.audio.voice import decode_voice_audio

    pcm = decode_voice_audio(wav(rate=rate, channels=channels))
    assert pcm[:6400] == bytes(6400)  # 200ms prefix at 16kHz signed16 mono.
    assert pcm[-48000:] == bytes(48000)  # 1500ms trailing silence for VAD.
    body = pcm[6400:-48000]
    assert len(body) // 2 == pytest.approx(round(16000 * 0.073), abs=1)
    values = struct.unpack(f"<{len(body) // 2}h", body)
    assert 3500 < math.sqrt(sum(x * x for x in values) / len(values)) < 5000


@pytest.mark.parametrize(
    "data",
    [b"", b"not audio", b"x" * (2 * 1024 * 1024 + 1)],
    ids=["empty", "invalid", "over-2MiB"],
)
def test_rejects_empty_invalid_or_oversized_input(data: bytes) -> None:
    from custom_components.sberhome.aiosber.audio.voice import decode_voice_audio

    with pytest.raises(AudioSourceError):
        decode_voice_audio(data)


def test_rejects_excess_decoded_duration_even_with_small_source() -> None:
    from custom_components.sberhome.aiosber.audio.voice import decode_voice_audio

    # 8kHz mono WAV is <0.5MiB but exceeds the 28-second speech limit.
    with pytest.raises(AudioSourceError):
        decode_voice_audio(wav(rate=8000, seconds=28.01))


def test_accepts_exact_duration_boundary_with_padding_under_30_seconds() -> None:
    from custom_components.sberhome.aiosber.audio.voice import decode_voice_audio

    pcm = decode_voice_audio(wav(rate=8000, seconds=28))
    assert len(pcm) == 950400  # (28+.2+1.5)*16000*2.


def test_playlist_is_rejected_without_fetching_external_media() -> None:
    from custom_components.sberhome.aiosber.audio.voice import decode_voice_audio

    playlist = b"#EXTM3U\n#EXT-X-TARGETDURATION:1\n#EXTINF:1,\nhttp://127.0.0.1:9/no-network.wav\n"
    with pytest.raises(AudioSourceError):
        decode_voice_audio(playlist)


def test_reports_missing_decoder_dependency(monkeypatch) -> None:
    import sys

    from custom_components.sberhome.aiosber.audio.stream import CodecUnavailableError
    from custom_components.sberhome.aiosber.audio.voice import decode_voice_audio

    monkeypatch.setitem(sys.modules, "av", None)
    with pytest.raises(CodecUnavailableError, match="Audio decoding is unavailable"):
        decode_voice_audio(wav())


def test_rejects_video_only_mp4() -> None:
    import av

    from custom_components.sberhome.aiosber.audio.voice import decode_voice_audio

    output = io.BytesIO()
    with av.open(output, mode="w", format="mp4") as container:
        stream = container.add_stream("mpeg4", rate=25)
        stream.width = stream.height = 16
        stream.pix_fmt = "yuv420p"
        frame = av.VideoFrame(16, 16, "yuv420p")
        for plane in frame.planes:
            plane.update(bytes(plane.buffer_size))
        for packet in stream.encode(frame) + stream.encode(None):
            container.mux(packet)

    with pytest.raises(AudioSourceError, match="The file contains no audio$"):
        decode_voice_audio(output.getvalue())


def test_rejects_valid_audio_container_without_any_samples() -> None:
    from custom_components.sberhome.aiosber.audio.voice import decode_voice_audio

    with pytest.raises(AudioSourceError, match="The file contains no audio samples"):
        decode_voice_audio(wav(seconds=0))
