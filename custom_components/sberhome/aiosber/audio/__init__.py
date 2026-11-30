"""Streaming, fixed-packet Opus audio without Home Assistant dependencies.

PyAV is loaded only inside the codec worker or an explicit availability probe.
HTTP clients are injected and remain owned by the caller.
"""

from .stream import (
    AudioSourceError,
    AudioStream,
    CodecUnavailableError,
    async_codec_available,
    codec_available,
)

__all__ = [
    "AudioSourceError",
    "AudioStream",
    "CodecUnavailableError",
    "async_codec_available",
    "codec_available",
]
