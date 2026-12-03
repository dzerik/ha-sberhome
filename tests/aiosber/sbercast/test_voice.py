"""Public Request9 flow against a scripted, certificate-pinned receiver."""

import asyncio
from collections import Counter

import pytest

from custom_components.sberhome.aiosber.sbercast import (
    CastCertificateError,
    CastProtocolError,
    wire,
)

from .test_backend import SOURCE
from .test_session import Harness

SID = 1_796_251_753_547_284_000
field = wire.field


async def test_late_vad_complete_gets_its_full_answer_window(monkeypatch):
    from custom_components.sberhome.aiosber.sbercast import voice

    loop = asyncio.get_running_loop()
    completed = loop.create_future()

    def respond(receiver, mid, action):
        if action == 1:
            receiver.enqueue(reply(mid, 1, 2))
        else:

            def finish_vad():
                completed.set_result(loop.time())
                receiver.enqueue(reply(mid, 2, 3))

            loop.call_later(0.17, finish_vad)

    monkeypatch.setattr(voice, "ANSWER_GRACE", 0.2)
    receiver = Receiver(respond)
    await receiver.session.async_send_voice(bytes(2))
    assert receiver.times[-1] - completed.result() >= 0.19


async def test_service_reply_cannot_exceed_answer_phase_deadline(monkeypatch, jump):
    from custom_components.sberhome.aiosber.sbercast import voice

    entered = asyncio.Event()
    interrupted = asyncio.Event()

    def respond(receiver, mid, action):
        receiver.enqueue(reply(mid, action, 2 if action == 1 else 3))
        if action == 2:
            receiver.enqueue(
                field(1, 2) + field(2, b"slow-ping") + field(5, field(3, b"")) + field(10, 1)
            )

    monkeypatch.setattr(voice, "ANSWER_GRACE", 0.03)
    receiver = Receiver(respond)
    original_send = receiver.ws.send

    async def send(raw):
        if wire.fields(raw).get(10) == 0:
            entered.set()
            asyncio.get_running_loop().call_soon(lambda: jump(0.04))
            try:
                await asyncio.Event().wait()
            finally:
                interrupted.set()
        else:
            await original_send(raw)

    receiver.ws.send = send
    await receiver.session.async_send_voice(bytes(2))
    assert entered.is_set() and interrupted.is_set() and receiver.ws.closed


@pytest.mark.parametrize("operation", [3, 10])
async def test_pacing_deadline_does_not_cancel_service_reply(operation):
    def respond(receiver, mid, action):
        receiver.enqueue(reply(mid, action, 2 if len(receiver.requests) < 3 else 4))
        if action == 2 and len(receiver.requests) == 2:
            receiver.enqueue(
                field(1, 2)
                + field(2, b"paced-service")
                + field(5, field(operation, b""))
                + field(10, 1)
            )

    receiver = Receiver(respond)
    original_send = receiver.ws.send

    async def send(raw):
        if wire.fields(raw).get(10) == 0:
            await asyncio.sleep(0.035)
        await original_send(raw)

    receiver.ws.send = send
    result = await receiver.session.async_send_voice(bytes(1280))
    assert result.status == 4 and result.packets_sent == 2
    assert [env[2] for env in receiver.services] == [b"paced-service"]
    assert receiver.times[2] - receiver.times[1] >= 0.035


async def test_stop_joins_close_of_untrusted_socket():
    entered = asyncio.Event()
    release = asyncio.Event()
    receiver = Receiver(None)
    receiver.ws.peer_certificate = b"mismatched certificate"

    async def close():
        entered.set()
        await release.wait()
        receiver.ws.closed = True

    receiver.ws.close = close
    owner = asyncio.create_task(receiver.session.async_send_voice(bytes(2)))
    await entered.wait()
    stopping = asyncio.create_task(receiver.session.async_stop())
    try:
        for _ in range(5):
            await asyncio.sleep(0)
        assert not stopping.done()
    finally:
        release.set()
        await stopping
    assert owner.done() and receiver.ws.closed and not receiver.ws.sent


def reply(mid, action, status, sid=SID, *, code=0, last=None):
    voice = field(1, action) + field(2, status) + field(4, sid)
    if last is not None:
        voice += field(5, last)
    return field(1, 2) + field(2, mid) + field(3, code) + field(5, field(9, voice))


class Receiver(Harness):
    def __init__(self, respond):
        super().__init__()
        self.requests = []
        self.services = []
        self.times = []
        self.respond = respond
        self.ws.send = self.send
        self.ws.recv = self.recv
        self.ticks = asyncio.Queue()
        self.receiving = False

    async def send(self, raw):
        self.ws.sent.append(raw)
        env = wire.fields(raw)
        if env.get(10) == 0:
            self.services.append(env)
            return
        assert env[1] == 2 and env[10] == 1
        assert env[3] == self.device.token.encode() and env[6] == 0
        assert env[11] == SOURCE.encode()
        request = wire.fields(wire.fields(env[5])[9])
        self.requests.append(request)
        self.times.append(asyncio.get_running_loop().time())
        mid, action = env[2], request[1]
        if action == 3:
            self.enqueue(reply(mid, 3, 4))
        else:
            self.respond(self, mid, action)

    def enqueue(self, item):
        self.ws.replies.put_nowait(item)

    async def recv(self):
        assert not self.receiving, "only one recv per connection"
        self.receiving = True
        try:
            if self.ws.replies.empty() and not self.ticks.empty():
                self.ticks.get_nowait()()
            item = await self.ws.replies.get()
            if isinstance(item, Exception):
                raise item
            return item
        finally:
            self.receiving = False


@pytest.fixture
async def jump(monkeypatch):
    loop = asyncio.get_running_loop()
    monotonic = loop.time
    offset = 0.0
    monkeypatch.setattr(loop, "time", lambda: monotonic() + offset)

    def advance(seconds):
        nonlocal offset
        offset += seconds
        loop.call_soon(lambda: None)

    return advance


@pytest.mark.parametrize("terminal", [3, 4])
async def test_real_request_receiver_id_terminal_and_grace(terminal, jump):
    def respond(r, mid, action):
        r.enqueue(reply(mid, action, 2 if action == 1 else terminal))
        if action == 2:
            r.ticks.put_nowait(lambda: jump(7.1))

    r = Receiver(respond)
    pcm = bytes(range(128)) * 5
    result = await r.session.async_send_voice(pcm)
    assert (result.status, result.samples_sent, result.packets_sent) == (terminal, 320, 1)
    assert r.requests == [
        {1: 1, 2: 1, 4: 1},
        {1: 2, 2: 1, 3: pcm, 4: 1, 7: SID},
        {1: 3, 2: 1, 4: 1, 7: SID},
    ]
    if terminal == 3:
        assert r.times[-1] - r.times[1] >= 7
    assert r.ws.closed and not r.udp_opens and not r.clock.leases


async def test_unknown_id_cannot_start_or_confirm_cancel(jump):
    sent = asyncio.Event()
    wrong_id = b"unrelated"

    def respond(r, mid, action):
        assert action == 1
        r.enqueue(reply(wrong_id, 1, 2))
        sent.set()

    r = Receiver(respond)
    task = asyncio.create_task(r.session.async_send_voice(bytes(640)))
    await sent.wait()
    await asyncio.sleep(0)
    assert [req[1] for req in r.requests] == [1]
    jump(10)
    with pytest.raises(CastProtocolError):
        await task
    assert r.requests[-1] == {1: 3, 2: 1, 4: 1}
    assert r.ws.closed


@pytest.mark.parametrize(
    "pcm", [b"", b"x", bytes(960002), "text"], ids=["empty", "odd", "oversize", "text"]
)
async def test_input_rejected_before_connection(pcm):
    r = Receiver(None)
    with pytest.raises(ValueError):
        await r.session.async_send_voice(pcm)
    assert not r.opens


async def test_pin_mismatch_and_closed():
    r = Receiver(None)
    r.ws.peer_certificate = b"different certificate"
    with pytest.raises(CastCertificateError):
        await r.session.async_send_voice(bytes(2))
    assert not r.ws.sent and r.ws.closed
    await r.session.async_close()
    with pytest.raises(RuntimeError):
        await r.session.async_send_voice(bytes(2))


@pytest.mark.parametrize(
    "bad",
    [
        lambda mid: reply(mid, 1, 4),
        lambda mid: reply(mid, 2, 2),
        lambda mid: reply(mid, 1, 2, 0),
        lambda mid: reply(mid, 1, 2, 2**63),
        lambda mid: reply(mid, 1, 2, code=5),
        lambda mid: reply(mid, 1, 2, last=3),
        lambda mid: field(1, 2) + field(2, mid),
        lambda mid: field(1, 2) + field(2, mid) + field(5, field(9, 1)),
    ],
)
async def test_invalid_start_never_sends_audio(bad):
    r = Receiver(lambda r, mid, action: r.enqueue(bad(mid)))
    with pytest.raises(CastProtocolError):
        await r.session.async_send_voice(bytes(2))
    assert [req[1] for req in r.requests] == [1, 3]
    assert r.ws.closed


@pytest.mark.parametrize(
    "failure",
    [
        lambda mid: reply(mid, 2, 3, SID + 1),
        lambda mid: reply(mid, 2, 6),
        lambda mid: OSError("sensitive disconnect"),
        lambda mid: TimeoutError("sensitive socket timeout"),
    ],
)
async def test_data_rejection_mismatch_and_disconnect(failure):
    def respond(r, mid, action):
        r.enqueue(reply(mid, 1, 2) if action == 1 else failure(mid))

    r = Receiver(respond)
    with pytest.raises(CastProtocolError) as error:
        await r.session.async_send_voice(bytes(1280))
    assert "sensitive" not in str(error.value)
    assert r.requests[-1][7] == SID and r.ws.closed


async def test_pacing_short_final_frame_and_services(jump):
    def respond(r, mid, action):
        if action == 1:
            for op in (3, 10, 18):
                req = field(1, 2) + field(2, bytes([op])) + field(5, field(op, b""))
                r.enqueue(req + field(9, 1) + field(10, 1))
            r.enqueue(reply(mid, action, 2))
        elif len(r.requests) == 2:
            r.enqueue(reply(mid, action, 2))
            r.ticks.put_nowait(lambda: jump(0.021))
        else:
            r.enqueue(reply(mid, action, 4))

    r = Receiver(respond)
    result = await r.session.async_send_voice(bytes(644))
    assert (result.status, result.samples_sent, result.packets_sent) == (4, 322, 2)
    assert [len(req[3]) for req in r.requests if 3 in req] == [640, 4]
    assert r.times[2] - r.times[1] >= 0.02
    assert [env[2] for env in r.services] == [b"\x03", b"\x0a"]
    assert all(env[9] == 1 and env[10] == 0 and 3 not in env for env in r.services)
    assert wire.fields(r.services[0][5]) == {3: field(1, b"")}
    meta = wire.fields(wire.fields(r.services[1][5])[10])
    info = wire.fields(wire.fields(meta[2])[1])
    product, serial = SOURCE.split("_", 1)
    assert info[2] == product.encode() and info[5] == serial.encode()
    assert meta[1] == 1 and meta[3] > 0


async def test_late_error_from_earlier_packet_during_grace(jump):
    first = None

    def respond(r, mid, action):
        nonlocal first
        if action == 1:
            r.enqueue(reply(mid, 1, 2))
        elif first is None:
            first = mid
            r.ticks.put_nowait(lambda: jump(0.021))
        else:
            r.enqueue(reply(mid, 2, 3))
            r.enqueue(reply(first, 2, 7))

    r = Receiver(respond)
    with pytest.raises(CastProtocolError):
        await r.session.async_send_voice(bytes(1280))
    assert r.requests[-1][1] == 3 and r.ws.closed


async def test_busy_and_repeated_cancellation_join_close():
    streaming, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    def respond(r, mid, action):
        if action == 1:
            r.enqueue(reply(mid, 1, 2))
        else:
            streaming.set()

    r = Receiver(respond)

    async def close():
        closing.set()
        await release.wait()
        r.ws.closed = True

    r.ws.close = close
    task = asyncio.create_task(r.session.async_send_voice(bytes(640)))
    await streaming.wait()
    with pytest.raises(RuntimeError):
        await r.session.async_send_voice(bytes(2))
    task.cancel()
    await closing.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert r.ws.closed and Counter(req[1] for req in r.requests) == {1: 1, 2: 1, 3: 1}


async def test_cancel_during_stream_survives_cleanup_failure():
    streaming = asyncio.Event()

    def respond(r, mid, action):
        if action == 1:
            r.enqueue(reply(mid, 1, 2))
        else:
            streaming.set()

    r = Receiver(respond)
    original = r.ws.send

    async def cancel_fails(raw):
        if wire.fields(wire.fields(wire.fields(raw)[5])[9])[1] == 3:
            raise OSError("sensitive disconnect")
        await original(raw)

    r.ws.send = cancel_fails
    task = asyncio.create_task(r.session.async_send_voice(bytes(640)))
    await streaming.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert r.ws.closed


async def test_missing_terminal_and_alien_frames(jump):
    def respond(r, mid, action):
        r.enqueue("irrelevant text")
        r.enqueue(field(1, 2))
        r.enqueue(reply(mid, action, 2))
        if action == 2:
            r.ticks.put_nowait(lambda: jump(0.03))
            r.ticks.put_nowait(lambda: jump(7.1))

    r = Receiver(respond)
    with pytest.raises(CastProtocolError, match="completion"):
        await r.session.async_send_voice(bytes(640))
    assert r.ws.closed


async def test_early_complete_stops_later_frames(jump):
    def respond(r, mid, action):
        r.enqueue(reply(mid, action, 2 if action == 1 else 3))
        if action == 2:
            r.ticks.put_nowait(lambda: jump(7.1))

    r = Receiver(respond)
    result = await r.session.async_send_voice(bytes(640 * 4))
    assert result.packets_sent == 1 and result.samples_sent == 320 and result.status == 3


async def test_cancel_requires_its_own_correlated_response(jump):
    first_send = None

    def respond(r, mid, action):
        nonlocal first_send
        if action == 2:
            first_send = mid
        r.enqueue(reply(mid, action, 2 if action == 1 else 4))

    r = Receiver(respond)
    original = r.ws.send

    async def send(raw):
        if wire.fields(wire.fields(wire.fields(raw)[5])[9])[1] == 3:
            r.enqueue(reply(first_send, 3, 4))
            r.ticks.put_nowait(lambda: jump(1.1))
        else:
            await original(raw)

    r.ws.send = send
    with pytest.raises(CastProtocolError, match="CANCEL"):
        await r.session.async_send_voice(bytes(2))
    assert r.ws.closed


async def test_original_failure_survives_error_in_cleanup():
    def respond(r, mid, action):
        r.enqueue(reply(mid, 1, 2) if action == 1 else reply(mid, 2, 4, SID + 1))

    r = Receiver(respond)

    async def failed_close():
        raise TimeoutError("sensitive error")

    r.ws.close = failed_close
    with pytest.raises(CastProtocolError, match="Mismatched"):
        await r.session.async_send_voice(bytes(640))
