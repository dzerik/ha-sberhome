"""Native TTS with compatibility imports and legacy scenario marker helpers."""

from .marker import (
    MARKER_PREFIX,
    build_marker,
    build_surrogate_name,
    match_surrogate,
    parse_marker,
)
from .service import SBER_SPEAKER_CATEGORY, TtsSurrogateService

__all__ = [
    "MARKER_PREFIX",
    "SBER_SPEAKER_CATEGORY",
    "TtsSurrogateService",
    "build_marker",
    "build_surrogate_name",
    "match_surrogate",
    "parse_marker",
]
