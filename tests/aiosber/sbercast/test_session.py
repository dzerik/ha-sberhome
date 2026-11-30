"""Pin before secrets; session lifecycle and bounded frame forwarding."""

import asyncio
import json
from dataclasses import FrozenInstanceError

import pytest

from custom_components.sberhome.aiosber.sbercast import CastDevice, SberCastSession, wire
from custom_components.sberhome.aiosber.sbercast.clock import ClockEstimate
from custom_components.sberhome.aiosber.sbercast.errors import (
    CastCertificateError,
    CastProtocolError,
)

from .test_backend import SOURCE, certificate, token


class WebSocket:
    def __init__(self, cert):
        import ssl

        self.peer_certificate = ssl.PEM_cert_to_DER_cert(cert)
        self.sent = []
        self.replies = asyncio.Queue()
        self.closed = False
        self.reject = False
        self.no_ack = False

    async def send(self, raw):
        self.sent.append(raw)
        env = wire.fields(raw)
        if not self.no_ack:
            reply = wire.field(1, 3) + wire.field(2, env[2]) + wire.field(6, b"")
            if self.reject:
                reply += wire.field(3, 5)
            self.replies.put_nowait(reply)

    async def recv(self):
        return await self.replies.get()

    async def close(self):
        self.closed = True

    @property
    def commands(self):
        return [
            wire.fields(wire.fields(wire.fields(wire.fields(raw)[8])[1])[160]) for raw in self.sent
        ]


class Datagram:
    local_ip = "10.0.0.2"
    port = 12348

    def __init__(self):
        self.packets = []
        self.closed = False

    async def async_send(self, packet):
        self.packets.append(packet)

    def close(self):
        self.closed = True


class Lease:
    estimate = ClockEstimate(100_000, 20, 3)

    def __init__(self):
        self.closed = False

    async def async_close(self):
        self.closed = True


class Clock:
    def __init__(self):
        self.leases = []

    async def async_acquire(self, host):
        lease = Lease()
        self.leases.append(lease)
        return lease


class Harness:
    def __init__(self):
        cert = certificate()
        self.ws = WebSocket(cert)
        self.udp = Datagram()
        self.clock = Clock()
        self.opens = []
        self.udp_opens = []
        self.context = None
        self.device = CastDevice(
            "serial", "sberboom-r2", "sberboom-r2_serial", token(9999999999), cert
        )
        self.session = SberCastSession(
            "10.0.0.1",
            self.device,
            SOURCE,
            ws_factory=self.open_ws,
            datagram_factory=self.open_udp,
            clock=self.clock,
        )

    async def open_ws(self, host, context):
        self.opens.append(host)
        self.context = context
        return self.ws

    async def open_udp(self, host):
        self.udp_opens.append(host)
        return self.udp


async def frames(count=2):
    for _ in range(count):
        yield b"a" * 160


async def test_probe_verifies_pin_without_start_audio_udp_or_clock():
    import ssl

    harness = Harness()
    await harness.session.async_probe()
    assert harness.opens == ["10.0.0.1"]
    assert harness.context.verify_mode == ssl.CERT_REQUIRED
    assert harness.ws.sent == []
    assert harness.udp_opens == []
    assert harness.clock.leases == []
    assert harness.ws.closed


async def test_certificate_mismatch_sends_no_token_or_audio():
    harness = Harness()
    harness.ws.peer_certificate = b"wrong certificate"
    with pytest.raises(CastCertificateError):
        await harness.session.async_play(frames())
    assert harness.ws.sent == []
    assert harness.ws.closed
    assert harness.udp.packets == []
    assert harness.clock.leases == []


async def test_eof_sends_cbr_and_stops_shared_session_with_cleanup():
    harness = Harness()
    progress = []
    await harness.session.async_play(frames(), on_progress=progress.append)
    assert progress == [1, 2]
    assert [len(packet) for packet in harness.udp.packets] == [168, 168]
    assert harness.udp.packets[1][:8] == b"\x01\x00\x00\x00\xc0\x03\x00\x00"
    commands = harness.ws.commands
    assert len(commands) == 2
    assert {2, 3, 9} <= commands[0].keys()
    assert commands[0][3] == commands[1][3]
    assert 4 in commands[0]
    assert 5 in commands[1]
    start = wire.fields(commands[0][4])
    settings = json.loads(start[1])
    assert settings["udpSettings"]["port"] == 12348
    assert wire.fields(start[3])[1] == b"sberboom-r2_serial"
    assert harness.session.counters.frames_sent == 2
    assert harness.session.counters.bytes_sent == 336
    with pytest.raises(FrozenInstanceError):
        harness.session.counters.frames_sent = 0
    assert harness.ws.closed and harness.udp.closed and harness.clock.leases[0].closed
    await harness.session.async_close()


async def test_stop_cancels_stalled_source_closes_iterator_and_sends_stop():
    harness = Harness()
    entered, closed = asyncio.Event(), asyncio.Event()

    async def blocked():
        try:
            entered.set()
            await asyncio.Event().wait()
            yield b"x" * 160
        finally:
            closed.set()

    task = asyncio.create_task(harness.session.async_play(blocked()))
    await entered.wait()
    await harness.session.async_stop()
    assert task.cancelled()
    assert closed.is_set()
    assert 5 in harness.ws.commands[-1]
    assert harness.ws.closed and harness.udp.closed
    await harness.session.async_stop()


async def test_invalid_frame_and_rejected_start_close_every_resource():
    harness = Harness()

    async def bad():
        yield b"x"

    with pytest.raises(CastProtocolError):
        await harness.session.async_play(bad())
    assert 5 in harness.ws.commands[-1]
    assert harness.ws.closed and harness.udp.closed
    harness = Harness()
    harness.ws.reject = True
    with pytest.raises(CastProtocolError):
        await harness.session.async_play(frames())
    assert harness.udp.packets == []
    assert harness.ws.closed and harness.udp.closed


async def test_alive_continues_when_source_stalls_and_close_stops():
    harness = Harness()
    first = asyncio.Event()

    async def blocked():
        yield b"a" * 160
        await asyncio.Event().wait()

    task = asyncio.create_task(
        harness.session.async_play(blocked(), on_progress=lambda count: first.set())
    )
    await first.wait()
    await asyncio.sleep(3.05)
    assert any(6 in command for command in harness.ws.commands)
    await harness.session.async_close()
    assert task.cancelled()
    assert 5 in harness.ws.commands[-1]
    with pytest.raises(RuntimeError):
        await harness.session.async_play(frames())


async def test_start_ack_timeout_still_sends_stop(monkeypatch):
    from custom_components.sberhome.aiosber.sbercast import session

    monkeypatch.setattr(session, "COMMAND_TIMEOUT", 0.01)
    monkeypatch.setattr(session, "STOP_TIMEOUT", 0.01)
    harness = Harness()
    harness.ws.no_ack = True
    with pytest.raises(CastProtocolError):
        await harness.session.async_play(frames())
    assert 5 in harness.ws.commands[-1]
    assert harness.ws.closed and harness.udp.closed


async def test_concurrent_play_is_rejected_without_overlapping_streams():
    harness = Harness()
    opened = asyncio.Event()

    async def blocked():
        opened.set()
        await asyncio.Event().wait()
        yield b"a" * 160

    first = asyncio.create_task(harness.session.async_play(blocked()))
    await opened.wait()
    with pytest.raises(RuntimeError):
        await harness.session.async_play(frames())
    await harness.session.async_stop()
    assert first.cancelled()


async def test_expired_jwt_and_invalid_backend_certificate_fail_before_connect():
    from dataclasses import replace

    from custom_components.sberhome.aiosber.sbercast.errors import CastAuthError

    harness = Harness()
    session = SberCastSession(
        "10.0.0.1", replace(harness.device, token=token(1)), SOURCE, ws_factory=harness.open_ws
    )
    with pytest.raises(CastAuthError):
        await session.async_play(frames())
    assert harness.opens == []
    session = SberCastSession(
        "10.0.0.1", replace(harness.device, certificate="bad"), SOURCE, ws_factory=harness.open_ws
    )
    with pytest.raises(CastCertificateError):
        await session.async_probe()
    assert harness.opens == []
    await session.async_close()
    with pytest.raises(RuntimeError):
        await session.async_probe()


async def test_network_send_error_is_sanitized_and_releases_resources():
    harness = Harness()

    async def fail(packet):
        raise OSError("sensitive transport context")

    harness.udp.async_send = fail
    with pytest.raises(CastProtocolError) as error:
        await harness.session.async_play(frames())
    assert "sensitive" not in str(error.value)
    assert harness.ws.closed and harness.udp.closed and harness.clock.leases[0].closed


async def test_stop_failure_after_eof_is_reported_after_all_resources_close():
    harness = Harness()
    original = harness.ws.send

    async def send(raw):
        command = wire.fields(wire.fields(wire.fields(wire.fields(raw)[8])[1])[160])
        if 5 in command:
            harness.ws.reject = True
        await original(raw)

    harness.ws.send = send
    with pytest.raises(CastProtocolError, match="stop"):
        await harness.session.async_play(frames())
    assert harness.ws.closed and harness.udp.closed and harness.clock.leases[0].closed


async def test_second_cancellation_cannot_interrupt_stop_cleanup():
    harness = Harness()
    source_entered, stop_entered, release_stop = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = harness.ws.send

    async def blocked():
        source_entered.set()
        await asyncio.Event().wait()
        yield b"a" * 160

    async def send(raw):
        command = wire.fields(wire.fields(wire.fields(wire.fields(raw)[8])[1])[160])
        if 5 in command:
            stop_entered.set()
            await release_stop.wait()
        await original(raw)

    harness.ws.send = send
    task = asyncio.create_task(harness.session.async_play(blocked()))
    await source_entered.wait()
    task.cancel()
    await stop_entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release_stop.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert harness.ws.closed and harness.udp.closed and harness.clock.leases[0].closed
