"""Bounded in-memory conversion of a voice command to native PCM16 mono16k."""

from __future__ import annotations

import io

from .stream import AudioSourceError, CodecUnavailableError

MAX_SOURCE_BYTES = 2 * 1024 * 1024
MAX_AUDIO_SAMPLES = 28 * 16000
_FORMATS = "wav,mp3,ogg,matroska,webm,mov,mp4,m4a,3gp,3g2,mj2,aac,flac"


def _deny_external(_url: str, _flags: int, _options: dict[str, str]) -> io.BytesIO:
    """Audio uploads never resolve nested playlists, files or network URLs."""
    raise AudioSourceError("External audio references are not supported")


def decode_voice_audio(data: bytes) -> bytes:
    """Decode at most28s, add VAD silence, and return less than30s of PCM.

    This synchronous codec operation belongs in the caller's executor. No
    audio file is written, and FFmpeg cannot follow external references.
    """
    if not isinstance(data, bytes) or not data or len(data) > MAX_SOURCE_BYTES:
        raise AudioSourceError("Voice audio must be a nonempty file of at most2MiB")
    try:
        import av
    except ImportError:
        raise CodecUnavailableError("Audio decoding is unavailable") from None

    pcm = bytearray()

    def append(frame: av.AudioFrame | None) -> None:
        if frame is None:
            return  # PyAV passthrough flush may return [None].
        size = frame.samples * 2
        if len(pcm) + size > MAX_AUDIO_SAMPLES * 2:
            raise AudioSourceError("Voice audio exceeds28seconds")
        pcm.extend(bytes(frame.planes[0])[:size])

    try:
        with av.open(
            io.BytesIO(data),
            mode="r",
            options={"format_whitelist": _FORMATS, "protocol_whitelist": ""},
            io_open=_deny_external,
        ) as container:
            if not container.streams.audio:
                raise AudioSourceError("The file contains no audio")
            resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
            for frame in container.decode(container.streams.audio[0]):
                if frame.sample_rate <= 0 or frame.samples / frame.sample_rate > 28:
                    raise AudioSourceError("Voice audio exceeds28seconds")
                for normalized in resampler.resample(frame):
                    append(normalized)
            for normalized in resampler.resample(None):
                append(normalized)
    except AudioSourceError:
        raise
    except (av.FFmpegError, OSError, ValueError):
        raise AudioSourceError("Voice audio cannot be decoded") from None
    if not pcm:
        raise AudioSourceError("The file contains no audio samples")
    return bytes(6400) + bytes(pcm) + bytes(48000)
