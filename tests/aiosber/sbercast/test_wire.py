"""Literal protobuf goldens, ACK validation and the fixed receiver audio buffer."""

import json
import struct

import pytest

from custom_components.sberhome.aiosber.sbercast import wire
from custom_components.sberhome.aiosber.sbercast.errors import CastProtocolError


def test_protobuf_literals_and_malformed_input():
    assert wire.field(160, b"") == b"\x82\x0a\x00"
    assert wire.field(2, 910) == b"\x10\x8e\x07"
    assert wire.fields(b"\x08\x03\x12\x02id") == {1: 3, 2: b"id"}
    for raw in (
        b"\x80",
        b"\x00",
        b"\x08\x01\x08\x02",
        b"\x12\x02a",
        b"\x0f",
        b"\x08" + b"\xff" * 10,
    ):
        with pytest.raises(CastProtocolError):
            wire.fields(raw)


def test_start_wire_uses_canonical_receiver_clock_and_dynamic_port():
    ids = wire.session_ids("source", "session")
    assert wire.fields(ids) == {2: b"source", 3: b"session", 9: b"source"}
    start = wire.fields(
        wire.start_payload("10.0.0.2", 12348, "session", "sberboom-r2_serial", -1999, 910)
    )
    assert start[2] == 910
    assert wire.fields(start[3]) == {1: b"sberboom-r2_serial", 2: 2**64 - 1}
    settings = json.loads(start[1])
    assert settings["sampleRate"] == 48000
    assert settings["udpSettings"] == {
        "FEC": {"ecc": 0, "msg": 1},
        "unicastList": "10.0.0.2",
        "udpProtocolVersion": 0,
        "type": "BOOM_BOX",
        "mrSessionId": "session",
        "port": 12348,
        "opusFrameSizeMs": 20,
        "resamplerQuality": "DEFAULT",
    }


def test_backend_envelope_and_ack_correlation():
    raw = wire.envelope(b"audio", "secret", "source", b"id")
    env = wire.fields(raw)
    assert env[1] == 3
    assert env[2] == b"id"
    assert env[3] == b"secret"
    assert env[6] == 0
    assert env[10] == 1
    assert env[11] == b"source"
    assert wire.fields(wire.fields(env[8])[1])[160] == b"audio"
    assert wire.ack(b"\x08\x03\x12\x02id\x32\x00", b"id") == 0
    assert wire.ack(b"\x08\x03\x12\x02id\x18\x05\x32\x00", b"id") == 5
    assert wire.ack(b"\x08\x03\x12\x03bad\x32\x00", b"id") is None
    assert wire.ack("text", b"id") is None
    assert wire.ack(b"\x08\x03\x12\x02id", b"id") is None


def test_audio_packet_rejects_vbr_and_wraps_native_32bit_counters():
    raw = wire.audio_packet(b"a" * 160, 2**32 + 1)
    assert len(raw) == 168
    assert raw[:8] == struct.pack("<II", 1, 960)
    assert raw[8:] == b"a" * 160
    for frame in (b"", b"a" * 159, b"a" * 161):
        with pytest.raises(CastProtocolError):
            wire.audio_packet(frame, 0)


@pytest.mark.parametrize(
    "raw",
    [
        b"\x08\x03\x12\x02id\x1a\x01x",
        b"\x08\x03\x12\x02id\x32\x02\x08\x01",
        b"\x08\x03\x12\x02id\x32\x03\x0a\x01\xff",
        b"\xff",
    ],
)
def test_ack_rejects_malformed_result_description_and_protobuf(raw):
    assert wire.ack(raw, b"id") is None


def test_varint_rejects_64bit_overflow():
    with pytest.raises(CastProtocolError):
        wire.fields(b"\x08" + b"\xff" * 9 + b"\x02")
