"""Small bounded protobuf subset for StarCommand160 and fixed CBR audio packets.

The native R2 receiver uses a fixed 168-byte datagram buffer at 20 ms: two
little-endian uint32 counters followed by exactly 160 bytes of raw Opus.
"""

from __future__ import annotations

import json
import struct

from .errors import CastProtocolError


def _varint(value: int) -> bytes:
    value &= (1 << 64) - 1
    result = bytearray()
    while value > 127:
        result.append((value & 127) | 128)
        value >>= 7
    result.append(value)
    return bytes(result)


def field(number: int, value: int | bytes) -> bytes:
    """Encode a scalar varint or length-delimited protobuf field."""
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    return _varint((number << 3) | 2) + _varint(len(value)) + value


def fields(raw: bytes) -> dict[int, int | bytes]:
    """Parse bounded scalar messages, rejecting duplicates and partial data."""
    pos = 0

    def read() -> int:
        nonlocal pos
        value = 0
        for shift in range(0, 70, 7):
            if pos >= len(raw):
                break
            byte = raw[pos]
            pos += 1
            value |= (byte & 127) << shift
            if not byte & 128:
                if value < 2**64:
                    return value
                break
        raise CastProtocolError("Malformed SberCast varint")

    values: dict[int, int | bytes] = {}
    while pos < len(raw):
        number, kind = divmod(read(), 8)
        if not 0 < number < 2**29 or number in values:
            raise CastProtocolError("Malformed SberCast fields")
        if kind == 0:
            values[number] = read()
        elif kind == 2:
            size = read()
            end = pos + size
            if end > len(raw):
                raise CastProtocolError("Truncated SberCast field")
            values[number] = raw[pos:end]
            pos = end
        else:
            raise CastProtocolError("Unsupported SberCast field type")
    return values


def speech_payload(message: str) -> bytes:
    """AssistantTextToSpeech158: empty BaseCommand1 and UTF8 text2.

    Limit our public API to 1000 characters; the firmware limit is unknown.
    A successful ACK means accepted, not finished speaking.
    """
    if not isinstance(message, str) or not message.strip() or len(message) > 1000:
        raise CastProtocolError("Invalid speech message", diagnostic_code="invalid_tts_message")
    try:
        encoded = message.encode("utf-8")
    except UnicodeEncodeError:
        raise CastProtocolError(
            "Invalid speech message", diagnostic_code="invalid_tts_message"
        ) from None
    return field(1, b"") + field(2, encoded)


def envelope(
    audio: bytes, token: str, source_id: str, message_id: bytes, *, command_field: int = 160
) -> bytes:
    """BACKEND_JWT StarCommand; default160 preserves the streaming contract."""
    return b"".join(
        (
            field(1, 3),
            field(2, message_id),
            field(3, token.encode()),
            field(6, 0),
            field(7, b"SberHome audio"),
            field(8, field(1, field(command_field, audio))),
            field(10, 1),
            field(11, source_id.encode()),
        )
    )


def ack(raw: bytes | str, message_id: bytes) -> int | None:
    """Return only a correlated response result; unsolicited messages are ignored."""
    if not isinstance(raw, bytes):
        return None
    try:
        env = fields(raw)
        if env.get(2) != message_id or env.get(1) != 3 or env.get(10, 0) != 0:
            return None
        code = env.get(3, 0)
        if not isinstance(code, int):
            return None
        if code:
            return code
        body = env.get(6)
        if not isinstance(body, bytes):
            return None
        description = fields(body).get(1, b"")
        if not isinstance(description, bytes):
            return None
        description.decode("utf-8")
        return 0
    except (CastProtocolError, UnicodeError):
        return None


def session_ids(source_id: str, session_id: str) -> bytes:
    """All audio commands carry the same master, sender and session identities."""
    return (
        field(2, source_id.encode()) + field(3, session_id.encode()) + field(9, source_id.encode())
    )


def start_payload(
    local_ip: str, port: int, session_id: str, receiver_id: str, offset_us: int, when_ms: int
) -> bytes:
    """Plan native mono_timestamp in local time with local-minus-remote offset."""
    settings = {
        "sampleRate": 48000,
        "udpSettings": {
            "FEC": {"ecc": 0, "msg": 1},
            "unicastList": local_ip,
            "udpProtocolVersion": 0,
            "type": "BOOM_BOX",
            "mrSessionId": session_id,
            "port": port,
            "opusFrameSizeMs": 20,
            "resamplerQuality": "DEFAULT",
        },
        "audiosync": {"stereo": 0},
        "echo": False,
        "correctUnderrunMaster": False,
    }
    offset_ms = abs(offset_us) // 1000 * (-1 if offset_us < 0 else 1)
    sync = field(1, receiver_id.encode()) + field(2, offset_ms)
    return (
        field(1, json.dumps(settings, separators=(",", ":")).encode())
        + field(2, when_ms)
        + field(3, sync)
    )


def audio_packet(frame: bytes, sequence: int) -> bytes:
    """Reject incompatible VBR packets instead of silently padding or truncating."""
    if len(frame) != 160:
        raise CastProtocolError("Audio must be Opus CBR64k with 20ms frames")
    return struct.pack("<II", sequence & 0xFFFFFFFF, (sequence * 960) & 0xFFFFFFFF) + frame
